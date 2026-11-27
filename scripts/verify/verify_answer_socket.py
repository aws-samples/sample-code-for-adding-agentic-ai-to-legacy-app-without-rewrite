# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Verify the Assist answer WebSocket end to end: `$connect` auth and a pushed turn answer.

This is an API Gateway WebSocket API. Other verify scripts read each turn with GET /chat/{turnId}; the Assist page does not. It
opens a WebSocket before it sends, and waits for the worker to push the answer. This script does what
the page does, so it checks, before a session, the path the demo conversation runs on:

  1. the socket refuses a connection with no token, and one with a token that is not a real one;
  2. it accepts Mary's access token, offered as the subprotocol ``bearer.<token>``, and answers with
     ``orderdesk.v1`` (never the protocol that carries the token);
  3. a read-only turn POSTed with an Idempotency-Key comes back as one pushed ``turn`` message for its
     turn, with no GET of the turn.

Read-only: it asks "Is order 10473 running late?", so no money moves.

    env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION AWS_REGION=us-west-2 \\
        services/agent/.venv/bin/python scripts/verify/verify_answer_socket.py
"""

import asyncio
import json
import sys
import time
import uuid

import _demo_env as env
import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

PROTOCOL = "orderdesk.v1"
USER_MESSAGE = "Is order 10473 running late?"
# The page waits this long for a push before it reads the turn (frontends/assist/src/api.ts).
PUSH_DEADLINE_S = 100


async def _refused(url: str, subprotocols: list[str]) -> int | str:
    """The HTTP status the handshake was refused with, or "accepted"."""
    try:
        async with connect(url, subprotocols=subprotocols, open_timeout=15):
            return "accepted"
    except InvalidStatus as exc:
        return exc.response.status_code


async def _pushed_turn(url: str, token: str) -> dict:
    out: dict = {}
    async with connect(url, subprotocols=[PROTOCOL, f"bearer.{token}"], open_timeout=15) as ws:
        out["subprotocol"] = ws.subprotocol
        submission_key = uuid.uuid4().hex
        t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=30) as h:
            resp = await h.post(
                env.invoke_api_url(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": submission_key,
                },
                json={"userMessage": USER_MESSAGE, "conversationId": uuid.uuid4().hex},
            )
        out["submit"] = resp.status_code
        turn_id = resp.json().get("turnId")
        deadline = t0 + PUSH_DEADLINE_S
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=deadline - time.monotonic())
            except TimeoutError:
                break
            message = json.loads(raw)
            if message.get("type") == "turn" and message.get("turnId") == turn_id:
                out["pushed_after_s"] = round(time.monotonic() - t0, 1)
                out["status"] = message.get("status")
                out["fetch_instead"] = bool(message.get("fetch"))
                out["reply"] = (message.get("reply") or message.get("error") or "")[:160]
                break
    return out


async def main() -> int:
    url = env.answer_websocket_url()
    with env.admin_password_auth_enabled():
        mary = env.access_token(env.refund_secret_name())

    no_token = await _refused(url, [PROTOCOL])
    bad_token = await _refused(url, [PROTOCOL, "bearer.not-a-token"])
    print(f"[connect] no token          -> {no_token}")
    print(f"[connect] a token that isn't -> {bad_token}")

    turn = await _pushed_turn(url, mary)
    print(f"[connect] Mary's token       -> accepted, subprotocol {turn.get('subprotocol')!r}")
    print(f"[turn]    POST /chat         -> {turn.get('submit')}")
    if "status" in turn:
        print(
            f"[turn]    pushed after {turn['pushed_after_s']} s: {turn['status']}"
            f"{' (too big to push: read the turn)' if turn['fetch_instead'] else ''}"
            f" :: {turn['reply']!r}"
        )
    else:
        print(f"[turn]    nothing pushed within {PUSH_DEADLINE_S} s")

    results = {
        "refuses_no_token": no_token in (401, 403),
        "refuses_a_bad_token": bad_token in (401, 403),
        "answers_orderdesk_v1": turn.get("subprotocol") == PROTOCOL,
        "turn_accepted": turn.get("submit") == 202,
        "answer_pushed": turn.get("status") == "done",
    }
    print("\n===== SUMMARY =====")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
