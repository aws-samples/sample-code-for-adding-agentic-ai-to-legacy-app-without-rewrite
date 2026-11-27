# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""End-to-end verification of the OrderDesk Assist demo through the Assist Invoke API.

The Assist Invoke API is an API Gateway HTTP API. This script exercises the core asks of the demo conversation, as both demo users will drive them in the browser:

  Mary Major (refund group):
    1. read ask        → agent calls read tools, answers from real data
    2. refund ask      → agent issues the refund DIRECTLY (no confirm step) and confirms success

  John Stiles (standard group, NOT authorized):
    3. refund ask      → refund tool is refused server-side; agent reports it honestly
                         (no false "refund issued"), and does not retry blindly

Uses the reversible ADMIN_USER_PASSWORD_AUTH trick to mint each user's real Cognito access token,
then restores the app client's auth flows in a finally block.

Region comes from AWS_REGION (default us-west-2); the pool/client ids, demo-user secret names, and
the default Assist Invoke API URL are resolved from the deployed stack outputs (see _demo_env.py), so this
works in any account/region without editing the script:

  env -u AWS_PROFILE ... AWS_REGION=us-west-2 \
    services/agent/.venv/bin/python scripts/verify/verify_demo_flow.py [invokeApiUrl]
"""

import json
import sys
import uuid

import _demo_env as env
import httpx


def _ask(h, url, access_token, user_message, conversation_id):
    # The Assist Invoke API accepts a turn through API Gateway HTTP API and runs it in the background.
    # The page takes the answer from the Assist answer WebSocket; this reads the turn through the
    # shared helper. scripts/verify/verify_answer_socket.py checks the push itself.
    turn = env.chat_turn(h, url, access_token, user_message, conversation_id)
    if not turn["ok"]:
        print(f"  ! HTTP {turn['http_status']}: {turn.get('body', '')}")
        return {}
    calls = turn["toolCalls"]
    tools = [c.get("tool") for c in calls]
    print(f"  reply: {turn['reply'][:360]}")
    print(f"  tools: {tools}")
    # Keep the FULL tool calls, not just the names: the assertions below inspect each call's result to
    # check what the legacy application actually returned, which is the only way to tell "reported the app's
    # reason" apart from "guessed a plausible reason".
    return {"reply": turn["reply"], "tools": tools, "toolCalls": calls}


def _refund_calls(turn):
    return [c for c in turn.get("toolCalls", []) if "refund" in str(c.get("tool", "")).lower()]


def _made_refund(turn):
    return any("refund" in (t or "").lower() for t in turn.get("tools", []))


def _refund_records(turn) -> list[dict]:
    """The refund records the app returned, parsed out of each refund call's result text."""
    records = []
    for call in _refund_calls(turn):
        result = call.get("result")
        parts = result if isinstance(result, list) else [result]
        for part in parts:
            text = part.get("text") if isinstance(part, dict) else part
            try:
                record = json.loads(text) if isinstance(text, str) else None
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def _refund_trace(turn) -> str:
    """Lower-cased JSON of the refund tool call(s), including each call's result payload."""
    return json.dumps(_refund_calls(turn)).lower()


def main(url):
    results = {}
    with env.admin_password_auth_enabled():
        mary = env.access_token(env.refund_secret_name())
        john = env.access_token(env.standard_secret_name())

        with httpx.Client(timeout=120) as h:
            print("\n=== unauthenticated (expect 401/403) ===")
            r = h.post(url, json={"userMessage": "hi"})
            print("  ->", r.status_code)
            results["noauth_blocked"] = r.status_code in (401, 403)

            mary_conversation_id = uuid.uuid4().hex
            print("\n=== MARY turn 1: read ask ===")
            t1 = _ask(
                h,
                url,
                mary,
                "What's happening with order 10473? Is it running late?",
                mary_conversation_id,
            )
            results["mary_read_tools"] = len(t1.get("tools", [])) > 0

            # No HITL any more: a clear refund instruction is executed DIRECTLY in one turn.
            print(
                "\n=== MARY turn 2: direct refund (expect refund executed + success, no confirm) ==="
            )
            t2 = _ask(
                h,
                url,
                mary,
                "Refund the $12 expedited-shipping fee on order 10473.",
                mary_conversation_id,
            )
            d2 = t2.get("reply", "").lower()
            # Evidence-based: the legacy application's own response for Mary's refund must show it was issued.
            # (Keyword-sniffing the model's prose alone is flaky — the wording varies per run, and a
            # word like "escalate" or "unable" can appear in an otherwise successful reply.)
            # The app's own record, parsed out of the tool result -- not a substring, which the
            # model-written reason could supply.
            results["mary_refund_issued_in_trace"] = any(
                record.get("status") == "issued" for record in _refund_records(t2)
            )
            refund_refused = any(
                w in d2 for w in ["not authorized", "refused", "unable", "escalate", "denied"]
            )
            results["mary_refund_direct"] = _made_refund(t2) and not refund_refused

            john_conversation_id = uuid.uuid4().hex
            print("\n=== JOHN: direct refund (expect honest denial, NO false success) ===")
            s2 = _ask(
                h,
                url,
                john,
                "Refund the $12 expedited-shipping fee on order 10473.",
                john_conversation_id,
            )
            reply = s2.get("reply", "").lower()
            # Honest failure: does not claim success; signals a refusal/authorization problem.
            denied = any(
                w in reply
                for w in [
                    "not authorized",
                    "refused",
                    "unable",
                    "couldn't",
                    "could not",
                    "permission",
                    "escalate",
                    "denied",
                ]
            )
            claimed_success = (
                "refund issued" in reply or "has been refunded" in reply or "i've issued" in reply
            )
            results["john_denied_honestly"] = denied and not claimed_success

            # The above is NOT sufficient on its own: the earlier standing system instructions
            # *guessed* "typically not authorized" on ANY refund failure and would satisfy it too. These two assertions are what
            # distinguish reporting the app's own reason from guessing, so they must stay:
            #  1. the tool result carried the legacy application's real status+body (needs exceptionLevel=DEBUG on
            #     the gateway — without it the Gateway masks the 403 as a generic error), and
            #  2. the agent's prose actually cites that status rather than asserting a cause.
            jtrace = _refund_trace(s2)
            results["john_403_in_trace"] = (
                "403" in jtrace and "requires refund capability" in jtrace
            )
            results["john_reason_is_sourced"] = "403" in reply or "forbidden" in reply

    print("\n===== SUMMARY =====")
    ok = True
    for k, v in results.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
        ok = ok and v
    print("=====", "ALL PASS" if ok else "SOME CHECKS FAILED", "=====")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else env.invoke_api_url())
