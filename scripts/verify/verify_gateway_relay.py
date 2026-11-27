# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""End-to-end verification of the AgentCore Gateway user-token relay (interceptor).

Proves that, with the caller's Cognito access token forwarded to the legacy application by the Gateway
REQUEST interceptor, the legacy application enforces per-user authorization itself:
  - Mary Major (refund group)   -> get_order succeeds (200)
  - John Stiles (standard group) -> create_refund is DENIED by the legacy application (403)
  - unauthenticated business calls fail through the legacy application's CloudFront VPC-origin
    endpoint; the full legacy OpenAPI remains visible while the Gateway exposes only its four allowed
    tools; the legacy console's same-origin `/api` proxy and response security headers work

Reversibly enables ADMIN_USER_PASSWORD_AUTH on the SPA client to mint tokens, then removes that flow
again in a finally block. Region comes from AWS_REGION (default us-west-2); the pool/client ids,
demo-user secret names and the legacy application URL come from the stack outputs; the default
AgentCore Gateway MCP URL is $AGENTCORE_GATEWAY_MCP_URL or found by name (see _demo_env.py). Run with
admin credentials for the account, from the default profile (the prefix below unsets the others):

  env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION -u AWS_ACCESS_KEY_ID \
      -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN AWS_REGION=us-west-2 \
      services/agent/.venv/bin/python scripts/verify/verify_gateway_relay.py [agentcore_gateway_mcp_url]
"""

import asyncio
import json
import sys
import uuid

import _demo_env as env
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

SECRETS = {"mary": env.refund_secret_name(), "john": env.standard_secret_name()}
# Direct Gateway calls do not pass through the Invoke API, so give this verification run one valid,
# unique stand-in turn ID. The interceptor still derives separate keys per rep and logical refund.
_VERIFY_TURN_ID = f"verify-{uuid.uuid4().hex}"


def _pick(tools, *must_contain, exclude=()):
    for t in tools:
        # Match on the operationId part after the "<target>___" prefix (the target name itself
        # contains "order", which would otherwise match everything).
        n = t.name.lower().split("___", 1)[-1]
        if all(s in n for s in must_contain) and not any(x in n for x in exclude):
            return t
    return None


def _required_args(tool, overrides: dict) -> dict:
    # MCP 1.x exposes the wire-format field name; MCP 2.x renamed it to snake_case.
    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", {})
    props = schema.get("properties", {})
    args = {}
    for name in schema.get("required", []):
        if name in overrides:
            args[name] = overrides[name]
        else:
            typ = (props.get(name) or {}).get("type", "string")
            args[name] = {"string": "verify", "integer": 1, "number": 1, "boolean": True}.get(
                typ, "verify"
            )
    # also apply overrides that match known optional props
    for k, v in overrides.items():
        if k in props and k not in args:
            args[k] = v
    return args


def _result_text(result) -> str:
    parts = []
    for c in result.content:
        parts.append(getattr(c, "text", "") or str(c))
    return " | ".join(parts)


def _result_json(result) -> dict:
    try:
        parsed = json.loads(_result_text(result))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_error(result) -> bool | None:
    """Read the MCP wire field across the 1.x and 2.x Python model names."""
    return getattr(result, "is_error", getattr(result, "isError", None))


async def _call(url: str, token: str, tool_name: str, args: dict):
    headers = {
        "Authorization": f"Bearer {token}",
        "X-OrderDesk-Turn-Id": _VERIFY_TURN_ID,
    }
    async with (
        create_mcp_http_client(headers=headers) as http,
        # MCP 1.x also yields a session-ID getter; MCP 2.x yields only the two streams.
        streamable_http_client(url, http_client=http) as (read, write, *_),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        listed = await session.list_tools()
        tool = next((t for t in listed.tools if t.name == tool_name), None)
        if tool is None:
            return listed.tools, None
        result = await session.call_tool(tool_name, args)
        return listed.tools, result


async def main(url: str):
    results = {}
    with env.admin_password_auth_enabled():
        mary_tok = env.access_token(SECRETS["mary"])
        john_tok = env.access_token(SECRETS["john"])
        print("[auth] minted access tokens for Mary and John")

        # Discover tools (as Mary) and select get_order + create_refund.
        tools, _ = await _call(url, mary_tok, "__list_only__", {})
        prefix = tools[0].name.split("___")[0] + "___" if tools and "___" in tools[0].name else ""
        print(f"\n[tools] {len(tools)} exposed by the Gateway (each named {prefix}<operation>):")
        for t in tools:
            print(f"   - {t.name.removeprefix(prefix)}")
        short_tool_names = {t.name.removeprefix(prefix) for t in tools}
        results["gateway_tool_allowlist_exact"] = short_tool_names == {
            "get_orders",
            "get_orders_shipment",
            "get_tickets",
            "post_orders_refunds",
        }

        get_order = _pick(tools, "get", "order", exclude=("shipment",))
        create_refund = _pick(tools, "refund", exclude=("list", "get"))
        if not (get_order and create_refund):
            # Not an assert: this is a real precondition for the rest of the run, and `assert`
            # is stripped under `python -O`. Exits non-zero like the sibling verify scripts.
            raise SystemExit("could not locate get_order / create_refund tools")

        # --- Mary reads an order: expect success ---
        args = _required_args(get_order, {"order_id": 10473, "orderId": 10473, "id": 10473})
        _, mary_res = await _call(url, mary_tok, get_order.name, args)
        print(f"\n[MARY get_order] tool={get_order.name} args={args}")
        print(f"   isError={_is_error(mary_res)}")
        mary_text = _result_text(mary_res)
        print(f"   result={mary_text[:600]}")
        results["mary_read_allowed"] = (
            not _is_error(mary_res) and _result_json(mary_res).get("id") == 10473
        )

        # --- RESPONSE interceptor: the contact fields must not survive the trip ---
        # The legacy application embeds the whole customer record in this response (verified by its
        # own test suite); the Gateway's RESPONSE interceptor is what narrows it. Checking here means
        # Step 3 proves BOTH halves of the interceptor in one run — the request side carried Mary's
        # identity, and the response side dropped what she did not need to send to a model.
        print("\n=== RESPONSE narrowing (customer contact PII) ===")
        leaked = [
            value
            for value in ("martha_rivera@example.com", "(206) 555-0142", "123 Any Street")
            if value in mary_text
        ]
        redacted = "[redacted]" in mary_text
        kept_name = "Martha Rivera" in mary_text
        print(f"   contact values leaked : {leaked or 'none'}")
        print(f"   '[redacted]' present  : {redacted}")
        print(f"   customer name kept    : {kept_name}")
        if leaked or not redacted or not kept_name:
            # Continue through authorization checks for complete diagnostics; the final summary fails.
            print("   *** WARNING: response narrowing did NOT apply as expected ***")
        else:
            print("   OK — contact fields removed, identity preserved")

        results["response_pii_redacted"] = not leaked and redacted and kept_name

        import time as _t

        nonce = int(_t.time())

        # --- Mary issues a refund: expect the legacy application to ALLOW it (2xx) ---
        mary_args = {
            "order_id": 10473,
            "amount": 1.5,
            "currency": "USD",
            "reason": "verify-mary",
            "Idempotency-Key": f"verify-mary-{nonce}",
        }
        _, mary_ref = await _call(url, mary_tok, create_refund.name, mary_args)
        print(f"\n[MARY create_refund] args={mary_args}")
        print(f"   isError={_is_error(mary_ref)}")
        mary_ref_text = _result_text(mary_ref)
        print(f"   result={mary_ref_text[:600]}")
        results["mary_refund_issued"] = (
            not _is_error(mary_ref) and _result_json(mary_ref).get("status") == "issued"
        )

        # --- John attempts a refund: expect the LEGACY APPLICATION to DENY with 403 ---
        john_args = {
            "order_id": 10473,
            "amount": 1.5,
            "currency": "USD",
            "reason": "verify-john",
            "Idempotency-Key": f"verify-john-{nonce}",
        }
        _, john_res = await _call(url, john_tok, create_refund.name, john_args)
        print(f"\n[JOHN create_refund] args={john_args}")
        print(f"   isError={_is_error(john_res)}")
        john_text = _result_text(john_res)
        print(f"   result={john_text[:600]}")
        results["john_refund_denied_by_app"] = bool(
            _is_error(john_res)
            and "403" in john_text
            and "requires refund capability" in john_text.lower()
        )
        # --- Direct-to-legacy-app checks (bypass the gateway) to confirm the legacy application's own status
        #     codes: this is the authoritative evidence ("John denied BY the legacy application"). ---
        import httpx

        legacy_application = env.legacy_application_url().rstrip("/")
        legacy_console = env.legacy_console_url().rstrip("/")
        print("\n=== direct legacy application and same-origin console proxy ===")
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as h:
            mary_direct = await h.get(
                f"{legacy_application}/orders/10473",
                headers={"Authorization": f"Bearer {mary_tok}"},
            )
            print(f"[MARY direct GET /orders/10473] -> {mary_direct.status_code}")
            john_direct = await h.post(
                f"{legacy_application}/orders/10473/refunds",
                headers={
                    "Authorization": f"Bearer {john_tok}",
                    "Idempotency-Key": f"direct-john-{nonce}",
                },
                json={"amount": 1.5, "currency": "USD", "reason": "verify-john-direct"},
            )
            print(
                f"[JOHN direct POST /orders/10473/refunds] -> {john_direct.status_code}  "
                f"body={john_direct.text[:200]}"
            )
            john_read = await h.get(
                f"{legacy_application}/orders/10473",
                headers={"Authorization": f"Bearer {john_tok}"},
            )
            print(
                f"[JOHN direct GET /orders/10473] -> {john_read.status_code} "
                "(reads need configured support-group access; both reps have it)"
            )

            no_auth = await h.get(f"{legacy_application}/orders/10473")
            openapi = await h.get(f"{legacy_application}/openapi.json")
            redoc = await h.get(f"{legacy_application}/redoc")
            console_proxy = await h.get(
                f"{legacy_console}/api/orders/10473",
                headers={"Authorization": f"Bearer {mary_tok}"},
            )
            proxy_key = f"console-proxy-{nonce}"
            proxy_refund_body = {
                "amount": 1.25,
                "currency": "USD",
                "reason": "verify-console-proxy",
            }
            proxy_refund_first = await h.post(
                f"{legacy_console}/api/orders/10473/refunds",
                headers={
                    "Authorization": f"Bearer {mary_tok}",
                    "Idempotency-Key": proxy_key,
                },
                json=proxy_refund_body,
            )
            proxy_refund_replay = await h.post(
                f"{legacy_console}/api/orders/10473/refunds",
                headers={
                    "Authorization": f"Bearer {mary_tok}",
                    "Idempotency-Key": proxy_key,
                },
                json={**proxy_refund_body, "reason": "same refund reworded"},
            )
            try:
                paths = openapi.json().get("paths", {}) if openapi.status_code == 200 else {}
            except (TypeError, ValueError):
                paths = {}
            try:
                console_order = console_proxy.json() if console_proxy.status_code == 200 else {}
            except (TypeError, ValueError):
                console_order = {}
            try:
                proxy_refund_created = (
                    proxy_refund_first.json() if proxy_refund_first.status_code == 201 else {}
                )
                proxy_refund_replayed = (
                    proxy_refund_replay.json() if proxy_refund_replay.status_code == 200 else {}
                )
            except (TypeError, ValueError):
                proxy_refund_created = {}
                proxy_refund_replayed = {}
            patch_modeled = "patch" in paths.get("/orders/{order_id}", {})

            print(f"[NO AUTH direct GET /orders/10473] -> {no_auth.status_code}")
            print(f"[direct OpenAPI contains legacy PATCH] -> {patch_modeled}")
            print(f"[direct GET /redoc] -> {redoc.status_code}")
            print(f"[console GET /api/orders/10473] -> {console_proxy.status_code}")
            print(
                "[console POST + replay /api/orders/10473/refunds] -> "
                f"{proxy_refund_first.status_code}, {proxy_refund_replay.status_code}"
            )

            results.update(
                {
                    "direct_mary_read_allowed": mary_direct.status_code == 200,
                    "direct_john_refund_denied": john_direct.status_code == 403
                    and "requires refund capability" in john_direct.text.lower(),
                    "direct_john_read_allowed": john_read.status_code == 200,
                    "unauthenticated_business_route_blocked": no_auth.status_code in (401, 403),
                    "legacy_patch_remains_in_application_spec": patch_modeled,
                    "legacy_redoc_remains_reachable": redoc.status_code == 200,
                    "legacy_console_same_origin_proxy_works": console_proxy.status_code == 200
                    and console_order.get("id") == 10473,
                    "legacy_console_proxy_preserves_write_and_idempotency": (
                        proxy_refund_first.status_code == 201
                        and proxy_refund_replay.status_code == 200
                        and proxy_refund_created.get("status") == "issued"
                        and proxy_refund_created.get("id") == proxy_refund_replayed.get("id")
                        and proxy_refund_replayed.get("reason") == "verify-console-proxy"
                    ),
                    "security_headers_present": all(
                        header in mary_direct.headers
                        for header in (
                            "cache-control",
                            "content-security-policy",
                            "strict-transport-security",
                            "x-content-type-options",
                            "x-frame-options",
                        )
                    ),
                    "server_header_suppressed": "uvicorn"
                    not in mary_direct.headers.get("server", "").lower(),
                }
            )

    print("\n===== SUMMARY =====")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not all(results.values()):
        raise SystemExit(1)
    print("===== ALL PASS =====")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else env.agentcore_gateway_mcp_url()))
