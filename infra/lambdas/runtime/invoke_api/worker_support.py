# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AWS plumbing for the Invoke API's presentation-focused async worker.

Clients stay lazy because this asset backs two Lambda functions with different environment variables
and IAM permissions: the HTTP handler hands work off, while the worker invokes AgentCore and pushes
answers to WebSocket connections.
"""

import hashlib
import json
import logging
import os
import secrets
import time

import boto3
from botocore.config import Config

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_TURNS_TABLE = os.environ.get("TURNS_TABLE", "")
_RUNTIME_NAME = os.environ.get("AGENT_RUNTIME_NAME", "")
_CONNECTIONS_TABLE = os.environ.get("CONNECTIONS_TABLE", "")
# Worker-only HTTPS management endpoint used by apigatewaymanagementapi; browsers use the separate
# wss:// AnswerWebSocketUrl from the stack output and frontend config.
_ANSWER_WEBSOCKET_MANAGEMENT_URL = os.environ.get("ANSWER_WEBSOCKET_MANAGEMENT_URL", "")

# Three bounds, each with margin over the one below: 75 s for the Runtime read, 90 s for the turn,
# and 100 s for the SPA's backstop. The server, rather than each client, decides when a turn failed.
_TURN_DEADLINE_SECONDS = 90
_AGENT_READ_TIMEOUT_SECONDS = 75

# No retry: a retry is a second model turn, and the model may make a different decision.
_AGENT_CLIENT_CONFIG = Config(
    retries={"total_max_attempts": 1, "mode": "standard"},
    connect_timeout=10,
    read_timeout=_AGENT_READ_TIMEOUT_SECONDS,
)

# The HTTP handoff must give up inside its 15 s Lambda timeout so its error path can run.
_HANDOFF_CLIENT_CONFIG = Config(
    retries={"total_max_attempts": 2, "mode": "standard"},
    connect_timeout=2,
    read_timeout=3,
)

_RUNTIME_CACHE_SECONDS = 60
_SERVING = frozenset({"READY", "UPDATING"})
_runtime_cache: dict = {"arn": None, "at": 0.0}

# Leave margin under API Gateway's 128 KB WebSocket message limit.
_PUSH_LIMIT_BYTES = 120_000

_NOT_STARTED = "The assistant is temporarily unavailable. Please try again."
_NOT_CONNECTED = "The assistant is not connected yet. Please try again in a moment."
_OUTCOME_UNKNOWN = (
    "The assistant did not finish this turn, and it may already have acted. "
    "Check the order before you ask again."
)

_clients: dict = {}


def client(service: str):
    """Return a cached boto3 client, creating it only when this Lambda needs the service."""
    if service not in _clients:
        kwargs: dict = {}
        if service == "bedrock-agentcore":
            kwargs["config"] = _AGENT_CLIENT_CONFIG
        if service == "lambda":
            kwargs["config"] = _HANDOFF_CLIENT_CONFIG
        if service == "apigatewaymanagementapi":
            kwargs["endpoint_url"] = _ANSWER_WEBSOCKET_MANAGEMENT_URL
        _clients[service] = boto3.client(service, **kwargs)
    return _clients[service]


def error_code(exc: Exception) -> str | None:
    return (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")


def runtime_session_id_for(rep_subject_id: str, conversation_id: str) -> str:
    """Bind a browser conversation to the rep identity verified by the HTTP authorizer.

    The Runtime gives each session its own microVM. Hashing both values keeps one conversation's turns
    together without allowing two reps who choose the same conversation ID to share a process. The
    64-character digest is within AgentCore's 33-256 character runtimeSessionId bounds.
    """
    return hashlib.sha256(f"{rep_subject_id}\n{conversation_id}".encode()).hexdigest()


def runtime_arn(*, refresh: bool = False) -> str | None:
    """Find a READY or UPDATING Runtime by name, caching only a positive answer briefly."""
    now = time.monotonic()
    cached = _runtime_cache["arn"]
    if cached and not refresh and now - _runtime_cache["at"] < _RUNTIME_CACHE_SECONDS:
        return cached

    arn = None
    kwargs: dict = {}
    while arn is None:
        response = client("bedrock-agentcore-control").list_agent_runtimes(**kwargs)
        for runtime in response.get("agentRuntimes", []):
            if (
                runtime.get("agentRuntimeName") == _RUNTIME_NAME
                and runtime.get("status") in _SERVING
            ):
                arn = runtime.get("agentRuntimeArn")
                break
        if not response.get("nextToken"):
            break
        kwargs = {"nextToken": response["nextToken"]}
    _runtime_cache.update(arn=arn, at=now)
    return arn


class NotConnected(Exception):
    """No serving Runtime exists by the expected name, so the turn did not start."""


class NotStarted(Exception):
    """The Runtime refused the invocation before running it, so trying again is safe."""


_REFUSED_BEFORE_START = frozenset({"ThrottlingException", "ServiceQuotaExceededException"})


def invoke_agent_turn(runtime_session_id: str, payload: bytes):
    """Invoke the named Runtime, refreshing discovery once if the cached Runtime disappeared."""
    for attempt in (1, 2):
        try:
            arn = runtime_arn(refresh=attempt == 2)
        except Exception as exc:  # noqa: BLE001 — lookup failed, so nothing started
            logger.exception("could not look up the runtime: %s", type(exc).__name__)
            raise NotConnected() from exc
        if not arn:
            raise NotConnected()
        try:
            response = client("bedrock-agentcore").invoke_agent_runtime(
                agentRuntimeArn=arn,
                runtimeSessionId=runtime_session_id,
                contentType="application/json",
                accept="application/json",
                payload=payload,
                traceId=_sampled_trace_header(),
            )
        except Exception as exc:  # noqa: BLE001
            code = error_code(exc)
            if code == "ResourceNotFoundException":
                if attempt == 1:
                    logger.warning("runtime %s is gone; looking it up again", arn)
                    continue
                raise NotConnected() from exc
            if code in _REFUSED_BEFORE_START:
                logger.warning("runtime refused the turn before running it: %s", code)
                raise NotStarted() from exc
            raise
        return json.loads(response["response"].read())
    raise NotConnected()


def _sampled_trace_header() -> str:
    """Ask AgentCore to trace this turn instead of forwarding Lambda's unsampled header."""
    root = f"1-{int(time.time()):08x}-{secrets.token_hex(12)}"
    return f"Root={root};Parent={secrets.token_hex(8)};Sampled=1"


def claim_turn_once(turn_id: str) -> bool:
    """Conditionally claim a pending, unclaimed turn before its deadline.

    Lambda can deliver an async event more than once even with retries disabled. Any failed claim,
    including a DynamoDB error, means the turn must not run because this invocation cannot prove it is
    the first delivery.
    """
    now = int(time.time())
    try:
        client("dynamodb").update_item(
            TableName=_TURNS_TABLE,
            Key={"turnId": {"S": turn_id}},
            UpdateExpression="SET claimedAt = :now",
            ConditionExpression=(
                "#s = :pending AND attribute_not_exists(claimedAt) AND deadlineAt > :now"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":now": {"N": str(now)}, ":pending": {"S": "pending"}},
        )
    except Exception as exc:  # noqa: BLE001 — any failed claim means do not run
        logger.warning(
            "turn %s not claimed (%s); not running it",
            turn_id,
            error_code(exc) or type(exc).__name__,
        )
        return False
    return True


def persist_turn_result(
    turn_id: str, reply: str, tool_calls: list, conversation_id: str | None
) -> None:
    _update_turn(
        turn_id,
        "SET #s = :s, reply = :r, toolCalls = :t, conversationId = :cid",
        {
            ":s": {"S": "done"},
            ":r": {"S": reply or ""},
            ":t": {"S": json.dumps(tool_calls or [])},
            ":cid": {"S": conversation_id or ""},
        },
    )


def persist_turn_failure(turn_id: str, message: str) -> None:
    _update_turn(
        turn_id,
        "SET #s = :s, #e = :m",
        {":s": {"S": "failed"}, ":m": {"S": message}},
    )


def _update_turn(turn_id: str, expression: str, values: dict) -> None:
    names = {"#s": "status"}
    if "#e" in expression:
        names["#e"] = "error"
    try:
        client("dynamodb").update_item(
            TableName=_TURNS_TABLE,
            Key={"turnId": {"S": turn_id}},
            UpdateExpression=expression,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except Exception as exc:  # noqa: BLE001 — the read deadline is the remaining fallback
        logger.exception("could not write turn result: %s", type(exc).__name__)


def turn_result_message(
    turn_id: str, reply: str, tool_calls: list, conversation_id: str | None
) -> dict:
    return {
        "type": "turn",
        "turnId": turn_id,
        "status": "done",
        "reply": reply or "",
        "toolCalls": tool_calls or [],
        "conversationId": conversation_id or "",
    }


def turn_failure_message(turn_id: str, message: str) -> dict:
    return {"type": "turn", "turnId": turn_id, "status": "failed", "error": message}


def push_to_answer_sockets(rep_subject_id: str, message: dict) -> None:
    """Best-effort push to every unexpired answer socket belonging to the rep."""
    if not (rep_subject_id and _CONNECTIONS_TABLE and _ANSWER_WEBSOCKET_MANAGEMENT_URL):
        return
    ddb = client("dynamodb")
    try:
        # The answer-connection table keeps its protocol-owned `sub` field and `bySub` GSI. Map the
        # verified rep subject ID to that Cognito boundary only in this query.
        items = ddb.query(
            TableName=_CONNECTIONS_TABLE,
            IndexName="bySub",
            KeyConditionExpression="#u = :sub",
            ExpressionAttributeNames={"#u": "sub"},
            ExpressionAttributeValues={":sub": {"S": rep_subject_id}},
        ).get("Items", [])
    except Exception as exc:  # noqa: BLE001
        logger.exception("could not look up answer sockets: %s", type(exc).__name__)
        return

    data = json.dumps(message).encode()
    if len(data) > _PUSH_LIMIT_BYTES:
        data = json.dumps(
            {**{key: message[key] for key in ("type", "turnId", "status")}, "fetch": True}
        ).encode()
    now = int(time.time())
    for item in items:
        if int(item.get("expiresAt", {}).get("N") or 0) <= now:
            continue
        connection_id = item.get("connectionId", {}).get("S", "")
        try:
            client("apigatewaymanagementapi").post_to_connection(
                ConnectionId=connection_id, Data=data
            )
        except Exception as exc:  # noqa: BLE001
            if error_code(exc) == "GoneException":
                _forget_connection(connection_id)
                continue
            logger.warning("push to a socket failed: %s", error_code(exc) or type(exc).__name__)


def _forget_connection(connection_id: str) -> None:
    """Remove a connection API Gateway reports gone; its TTL remains the fallback."""
    try:
        client("dynamodb").delete_item(
            TableName=_CONNECTIONS_TABLE, Key={"connectionId": {"S": connection_id}}
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("could not remove a gone connection: %s", type(exc).__name__)
