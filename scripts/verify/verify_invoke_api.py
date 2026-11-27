# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Verify the Invoke API: submit a turn as Mary, poll the turn → agent reply + tool trace.

The endpoint is submit/poll (`POST /chat` returns 202 + turnId, `GET /chat/{turnId}` carries the
result) because an agent turn outlives API Gateway's 30 s integration cap; `env.chat_turn` drives
both phases.

Also checks the JWT authorizer rejects both an unauthenticated request and a Cognito ID token; only
an access token may complete a turn. Reversibly mints Mary's tokens via
ADMIN_USER_PASSWORD_AUTH. Region comes from AWS_REGION (default us-west-2);
pool/client ids, the demo-user secret, and the default Invoke API URL are resolved from the deployed
stack outputs (see _demo_env.py):

  env -u AWS_PROFILE ... AWS_REGION=us-west-2 services/agent/.venv/bin/python \
      scripts/verify/verify_invoke_api.py [invokeApiUrl]
"""

import sys
import uuid

import _demo_env as env
import httpx

REFUND_SECRET = env.refund_secret_name()


def main(url):
    results = {}
    with env.admin_password_auth_enabled():
        tokens = env.auth_result(REFUND_SECRET)
    access, idtok = tokens["AccessToken"], tokens["IdToken"]
    with httpx.Client(timeout=90) as h:
        print("[no-auth] expect 401/403")
        r = h.post(url, json={"userMessage": "hi"})
        print("  ->", r.status_code)
        results["unauthenticated_blocked"] = r.status_code in (401, 403)

        print("[access token] POST /chat to submit, then poll GET /chat/{turnId}")
        turn = env.chat_turn(
            h, url, access, "What's happening with order 10473? Is it late?", uuid.uuid4().hex
        )
        print("  ->", turn["http_status"])
        if turn["ok"]:
            print("  reply:", turn["reply"][:400])
            print("  toolCalls:", [c.get("tool") for c in turn["toolCalls"]])
        else:
            print("  body:", turn.get("body", ""))
        results["access_token_turn_completed"] = bool(turn["ok"] and turn["toolCalls"])

        id_token_response = h.post(
            url,
            headers={"Authorization": f"Bearer {idtok}"},
            json={"userMessage": "hi", "conversationId": "id-token-security-check"},
        )
        print("[id token] expect 401/403 ->", id_token_response.status_code)
        results["id_token_rejected"] = id_token_response.status_code in (401, 403)

    print("\n===== SUMMARY =====")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else env.invoke_api_url()))
