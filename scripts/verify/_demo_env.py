# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Shared config resolution for the OrderDesk verify/reset scripts.

Nothing here is hardcoded to a single account, region, or deploy. Two knobs pick the deploy:

  * ``AWS_REGION``        - region to talk to (default ``us-west-2``).
  * ``ORDERDESK_APP_NAME`` - the CDK ``appName`` context (default ``orderdesk``), which is the
                             prefix of every stack name (``<app>-auth``, ``<app>-agentcore``, ...).

Every concrete identifier the scripts need - Cognito user-pool / client id, demo-user secret names,
Invoke API URL, Memory id, legacy application URL - is read from the corresponding CloudFormation
stack **outputs**, so the scripts follow the deploy into any account/region instead of pinning a
specific pool id or endpoint. The Gateway and the Runtime are not CloudFormation's (the session builds
them), so they are found by the names the session gives them. ``$AGENTCORE_GATEWAY_MCP_URL``,
``$RUNTIME_ARN`` and ``$MEMORY_ID`` win over those lookups when set (as after
``source /tmp/oc.env``).
"""

import contextlib
import functools
import json
import os
import time
import uuid

import boto3

REGION = os.environ.get("AWS_REGION") or "us-west-2"
APP_NAME = os.environ.get("ORDERDESK_APP_NAME") or "orderdesk"

AUTH_STACK = f"{APP_NAME}-auth"
AGENTCORE_STACK = f"{APP_NAME}-agentcore"
LEGACY_APP_STACK = f"{APP_NAME}-legacy-app"
LEGACY_FRONTEND_STACK = f"{APP_NAME}-legacy-frontend"


def client(service: str):
    """A boto3 client bound to the resolved region."""
    return boto3.client(service, region_name=REGION)


@functools.cache
def stack_outputs(stack_name: str) -> dict[str, str]:
    """Return ``{OutputKey: OutputValue}`` for a stack (cached per process)."""
    cfn = boto3.client("cloudformation", region_name=REGION)
    stacks = cfn.describe_stacks(StackName=stack_name)["Stacks"]
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}


def output(stack_name: str, key: str) -> str:
    outs = stack_outputs(stack_name)
    if key not in outs:
        raise RuntimeError(
            f"output {key!r} not found on stack {stack_name!r}; available: {sorted(outs)}"
        )
    return outs[key]


# --- Auth stack ---------------------------------------------------------------------------------
def user_pool_id() -> str:
    return output(AUTH_STACK, "UserPoolId")


def user_pool_client_id() -> str:
    return output(AUTH_STACK, "UserPoolClientId")


def refund_secret_name() -> str:
    """Secret for the refund-capable demo rep (Mary Major)."""
    return output(AUTH_STACK, "MarySecretName")


def standard_secret_name() -> str:
    """Secret for the standard (non-refund) demo rep (John Stiles)."""
    return output(AUTH_STACK, "JohnSecretName")


# --- AgentCore stack ----------------------------------------------------------------------------
def invoke_api_url() -> str:
    return output(AGENTCORE_STACK, "InvokeApiUrl")


def answer_websocket_url() -> str:
    """Browser WebSocket endpoint for finished-turn pushes (wss://.../live)."""
    return output(AGENTCORE_STACK, "AnswerWebSocketUrl")


def chat_turn(
    h,
    url: str,
    access_token: str,
    user_message: str,
    conversation_id: str,
    *,
    timeout_s: float = 180.0,
    poll_interval_s: float = 1.0,
) -> dict:
    """Run one Assist turn through its Invoke API, then read ``GET /chat/{turnId}`` until done.

    The Assist Invoke API is an API Gateway HTTP API. It accepts a turn with one request, while the
    Assist SPA receives the answer over its API Gateway WebSocket API, so a turn's length is never
    bounded by the HTTP API's 30 s integration cap (see
    ``infra/lambdas/runtime/invoke_api/index.py``). These scripts read the turn route instead, which is
    simpler here and returns the same answer.

    Each call sends a fresh submission ``Idempotency-Key``, as the SPA does per Send. Returns the
    finished turn as ``reply`` / ``toolCalls`` / ``conversationId``, plus ``ok`` and ``http_status``.
    ``ok`` is False for a transport failure, a failed turn, or a turn that never finished; ``body``
    then carries the reason.
    """
    auth = {"Authorization": f"Bearer {access_token}"}
    empty = {"reply": "", "toolCalls": []}

    submit = h.post(
        url,
        headers={**auth, "Idempotency-Key": uuid.uuid4().hex},
        json={"userMessage": user_message, "conversationId": conversation_id},
    )
    if submit.status_code not in (200, 202):
        return {"ok": False, "http_status": submit.status_code, "body": submit.text[:300], **empty}
    turn_id = (submit.json() or {}).get("turnId")
    if not turn_id:
        return {
            "ok": False,
            "http_status": submit.status_code,
            "body": "no turnId returned",
            **empty,
        }

    poll_url = f"{url.rstrip('/')}/{turn_id}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(poll_interval_s)
        poll = h.get(poll_url, headers=auth)
        if poll.status_code != 200:
            return {"ok": False, "http_status": poll.status_code, "body": poll.text[:300], **empty}
        turn = poll.json() or {}
        status = turn.get("status")
        if status == "failed":
            return {
                "ok": False,
                "http_status": 200,
                "body": turn.get("error") or "the turn failed",
                **empty,
            }
        if status == "done":
            return {
                "ok": True,
                "http_status": 200,
                "reply": turn.get("reply") or "",
                "toolCalls": turn.get("toolCalls") or [],
                "conversationId": turn.get("conversationId") or conversation_id,
            }
    return {
        "ok": False,
        "http_status": 504,
        "body": f"the turn did not finish within {timeout_s:.0f}s",
        **empty,
    }


# --- The AgentCore resources the session builds: found by name -------------------------------
# AgentCore Gateway and AgentCore Runtime are built in the session (or by scripts/steps/finalize.sh), not by
# CloudFormation, so there is no stack output for them. An env var wins (the exports typed in the
# session, /tmp/oc.env); without one they are found by the fixed names the steps give them.
GATEWAY_NAME = f"{APP_NAME}-gateway"
RUNTIME_NAME = f"{APP_NAME}_runtime"


def _paginate(fn, list_key: str, **kwargs):
    while True:
        resp = fn(**kwargs)
        yield from resp.get(list_key, [])
        if not resp.get("nextToken"):
            return
        kwargs["nextToken"] = resp["nextToken"]


def agentcore_gateway_mcp_url() -> str:
    if os.environ.get("AGENTCORE_GATEWAY_MCP_URL"):
        return os.environ["AGENTCORE_GATEWAY_MCP_URL"]
    ctl = client("bedrock-agentcore-control")
    for gw in _paginate(ctl.list_gateways, "items"):
        if gw.get("name") == GATEWAY_NAME:
            return ctl.get_gateway(gatewayIdentifier=gw["gatewayId"])["gatewayUrl"]
    raise RuntimeError(f"no Gateway named {GATEWAY_NAME!r}: build it first (Step 2 / finalize.sh)")


def agent_runtime_arn() -> str:
    if os.environ.get("RUNTIME_ARN"):
        return os.environ["RUNTIME_ARN"]
    ctl = client("bedrock-agentcore-control")
    for rt in _paginate(ctl.list_agent_runtimes, "agentRuntimes"):
        if rt.get("agentRuntimeName") == RUNTIME_NAME:
            return rt["agentRuntimeArn"]
    raise RuntimeError(f"no Runtime named {RUNTIME_NAME!r}: build it first (Step 4 / finalize.sh)")


def memory_id() -> str:
    return os.environ.get("MEMORY_ID") or output(AGENTCORE_STACK, "MemoryId")


# --- Legacy application stack -------------------------------------------------------------------
def legacy_application_url() -> str:
    return output(LEGACY_APP_STACK, "LegacyApplicationUrl")


def legacy_application_openapi_url() -> str:
    return output(LEGACY_APP_STACK, "LegacyApplicationOpenApiUrl")


def legacy_console_url() -> str:
    return output(LEGACY_FRONTEND_STACK, "LegacyConsoleUrl")


# --- Demo-user access tokens ---------------------------------------------------------------------
# The app client does not permit ADMIN_USER_PASSWORD_AUTH (correctly — it is a password-grant flow).
# The verify scripts turn it on just long enough to mint each demo user's real Cognito access token,
# then take the flow off again, as deployed. Kept here, in one place, because it is a *mutation of a
# live auth resource with a mandatory restore*, and two copies of that is one copy too many.
_UPDATABLE_CLIENT_FIELDS = [
    "ClientName",
    "RefreshTokenValidity",
    "AccessTokenValidity",
    "IdTokenValidity",
    "TokenValidityUnits",
    "ReadAttributes",
    "WriteAttributes",
    "ExplicitAuthFlows",
    "SupportedIdentityProviders",
    "CallbackURLs",
    "LogoutURLs",
    "DefaultRedirectURI",
    "AllowedOAuthFlows",
    "AllowedOAuthScopes",
    "AllowedOAuthFlowsUserPoolClient",
    "AnalyticsConfiguration",
    "PreventUserExistenceErrors",
    "EnableTokenRevocation",
    "EnablePropagateAdditionalUserContextData",
    "AuthSessionValidity",
]


def _client_config() -> dict:
    idp = client("cognito-idp")
    described = idp.describe_user_pool_client(
        UserPoolId=user_pool_id(), ClientId=user_pool_client_id()
    )["UserPoolClient"]
    return {k: described[k] for k in _UPDATABLE_CLIENT_FIELDS if k in described}


_ADMIN_PASSWORD_FLOW = "ALLOW_ADMIN_USER_PASSWORD_AUTH"  # nosec B105 -- a Cognito auth-flow name  # pragma: allowlist secret


@contextlib.contextmanager
def admin_password_auth_enabled():
    """Temporarily allow ADMIN_USER_PASSWORD_AUTH on the demo app client, restoring it on exit.

    The restore runs in a ``finally``, so it happens even if the body raises or the caller is
    interrupted mid-verification. Leaving a password grant enabled on a demo pool would be a real
    (if small) regression in the deployed posture, not just untidiness.

    The restore always removes the password flow, rather than writing back exactly what was read.
    Two of these scripts run back to back can read the client before the previous restore has
    propagated, see the flow still on, and would otherwise "restore" it on. The deployed client
    never allows it (``infra/lib/auth-stack.ts``), so removing it is the deployed posture.
    """
    original = _client_config()
    flows = set(original.get("ExplicitAuthFlows", []) or [])
    restored = dict(original)
    restored["ExplicitAuthFlows"] = sorted(flows - {_ADMIN_PASSWORD_FLOW})
    enabled = dict(original)
    enabled["ExplicitAuthFlows"] = sorted(flows | {_ADMIN_PASSWORD_FLOW})
    idp = client("cognito-idp")
    try:
        idp.update_user_pool_client(
            UserPoolId=user_pool_id(), ClientId=user_pool_client_id(), **enabled
        )
        yield
    finally:
        idp.update_user_pool_client(
            UserPoolId=user_pool_id(), ClientId=user_pool_client_id(), **restored
        )
        print("[restore] client auth flows restored")


# The client update that enables the flow can take a few seconds to reach sign-in; measured, a script
# started straight after another one's restore got "Auth flow not enabled for this client".
_FLOW_PROPAGATION_TRIES = 15
_FLOW_PROPAGATION_WAIT_S = 1.0


def auth_result(secret_name: str) -> dict:
    """Sign a demo user in and return Cognito's ``AuthenticationResult`` (access and ID tokens).

    Call inside ``admin_password_auth_enabled()``.
    """
    credentials = json.loads(
        client("secretsmanager").get_secret_value(SecretId=secret_name)["SecretString"]
    )
    idp = client("cognito-idp")
    for attempt in range(_FLOW_PROPAGATION_TRIES):
        try:
            return idp.admin_initiate_auth(
                UserPoolId=user_pool_id(),
                ClientId=user_pool_client_id(),
                AuthFlow="ADMIN_USER_PASSWORD_AUTH",
                AuthParameters={
                    "USERNAME": credentials["username"],
                    "PASSWORD": credentials["password"],
                },
            )["AuthenticationResult"]
        except idp.exceptions.InvalidParameterException as e:
            not_yet = "Auth flow not enabled" in str(e)
            if not not_yet or attempt == _FLOW_PROPAGATION_TRIES - 1:
                raise
            time.sleep(_FLOW_PROPAGATION_WAIT_S)
    raise AssertionError("unreachable")


def access_token(secret_name: str) -> str:
    """Mint a demo user's real Cognito access token. Call inside ``admin_password_auth_enabled()``."""
    return auth_result(secret_name)["AccessToken"]
