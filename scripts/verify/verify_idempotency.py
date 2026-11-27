# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Verify both idempotency-key scopes from Assist Send through legacy-application dedupe.

A pre-session check, never a facilitated-session step: it issues real refunds (USD 1.50, 1.25 and
1.50) on order 10473 as Mary.

  1. Assist Invoke API (API Gateway HTTP API): one submission ``Idempotency-Key`` sent across two HTTP
     attempts with the same ``userMessage`` and ``conversationId`` maps to one accepted turn; reusing
     that submission key with another user message is refused with 409.
  2. AgentCore Gateway: refund calls carrying the same turn ID and logical refund get one stable refund
     ``Idempotency-Key`` across tool-call attempts, so the legacy application replays the first refund
     even when the reason is reworded. Another amount in that turn, or another turn ID, is another
     refund.

    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION AWS_REGION=us-west-2 \\
        services/agent/.venv/bin/python scripts/verify/verify_idempotency.py
"""

import asyncio
import json
import sys
import uuid

import _demo_env as env
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

REFUND_TOOL = "orderdesk-api-target___post_orders_refunds"
REFUND = {"order_id": 10473, "amount": 1.5, "currency": "USD", "reason": "verify-idempotency"}


def _invoke_api(token: str) -> dict:
    url = env.invoke_api_url()
    auth = {"Authorization": f"Bearer {token}"}
    out = {}
    with httpx.Client(timeout=30) as h:
        out["status_online"] = h.get(url, headers=auth).json().get("agent") == "online"
        submission_key = uuid.uuid4().hex
        body = {"userMessage": "Is order 10473 running late?", "conversationId": uuid.uuid4().hex}
        first = h.post(url, headers={**auth, "Idempotency-Key": submission_key}, json=body)
        again = h.post(url, headers={**auth, "Idempotency-Key": submission_key}, json=body)
        other = h.post(
            url,
            headers={**auth, "Idempotency-Key": submission_key},
            json={**body, "userMessage": "Something else"},
        )
        print(f"[assist invoke api] first {first.status_code} {first.json()}")
        print(f"[assist invoke api] again {again.status_code} {again.json()}")
        print(
            f"[assist invoke api] other user message, same submission key -> "
            f"{other.status_code} {other.json()}"
        )
        out["same_key_is_one_turn"] = (
            first.status_code == again.status_code == 202
            and first.json()["turnId"] == again.json()["turnId"]
        )
        out["reused_key_refused"] = other.status_code == 409
    return out


async def _refund(url: str, token: str, turn_id: str | None, **changes) -> str:
    headers = {"Authorization": f"Bearer {token}"}
    if turn_id:
        headers["X-OrderDesk-Turn-Id"] = turn_id
    async with (
        create_mcp_http_client(headers=headers) as http,
        # MCP 1.x also yields a session-ID getter; MCP 2.x yields only the two streams.
        streamable_http_client(url, http_client=http) as (read, write, *_),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool(REFUND_TOOL, {**REFUND, **changes})
    text = " ".join(getattr(c, "text", "") for c in result.content)
    try:
        return json.loads(text)["id"]
    except (ValueError, KeyError, TypeError):
        return f"(no refund id: {text[:200]})"


async def _gateway(token: str) -> dict:
    url = env.agentcore_gateway_mcp_url()
    turn = f"verify-{uuid.uuid4().hex}"
    a = await _refund(url, token, turn)
    b = await _refund(url, token, turn)
    reworded = await _refund(url, token, turn, reason="verify-idempotency, worded again")
    other_amount = await _refund(url, token, turn, amount=1.25)
    c = await _refund(url, token, f"verify-{uuid.uuid4().hex}")
    print(f"[gateway] same turn ID, same refund, twice -> {a} / {b}")
    print(f"[gateway] same turn, reason reworded        -> {reworded}")
    print(f"[gateway] same turn, another amount         -> {other_amount}")
    print(f"[gateway] another turn ID                  -> {c}")
    return {
        "same_turn_is_one_refund": a == b and "no refund" not in a,
        "reworded_reason_is_the_same_refund": reworded == a,
        "another_amount_is_another_refund": other_amount not in (a, c)
        and "no refund" not in other_amount,
        "other_turn_is_new": c != a and "no refund" not in c,
    }


def main() -> None:
    with env.admin_password_auth_enabled():
        mary = env.access_token(env.refund_secret_name())
    results = {**_invoke_api(mary), **asyncio.run(_gateway(mary))}
    print("\n===== SUMMARY =====")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
