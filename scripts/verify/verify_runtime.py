# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""End-to-end check of the AgentCore Runtime: invoke the agent as Mary Major and confirm it
reaches the Gateway, calls tools, and replies.

Reversibly enables ADMIN_USER_PASSWORD_AUTH to mint Mary's access token (restoring the client straight
after), invokes AgentCore Runtime with one Assist user message and prints the reply plus the
model-reported tool trace. Region comes from AWS_REGION (default us-west-2); pool/client ids and the demo-user secret come from the stack outputs;
the default Runtime ARN is $RUNTIME_ARN or found by name (see _demo_env.py). Run with admin credentials
for the account, from the default profile (the prefix below unsets the others):

  env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION -u AWS_ACCESS_KEY_ID \
      -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN AWS_REGION=us-west-2 \
      services/agent/.venv/bin/python scripts/verify/verify_runtime.py [agentRuntimeArn]
"""

import json
import sys
import uuid

import _demo_env as env

REFUND_SECRET = env.refund_secret_name()

agentcore = env.client("bedrock-agentcore")


def main(runtime_arn: str):
    with env.admin_password_auth_enabled():
        mary = env.access_token(REFUND_SECRET)
        print("[auth] minted Mary Major access token")

    payload = {
        "userMessage": "What's happening with order 10473? Is it late?",
        "accessToken": mary,
        "conversationId": uuid.uuid4().hex,
        "turnId": uuid.uuid4().hex,
    }
    # AWS boundary: this is the Runtime API's identity-bound session field, not conversationId.
    runtime_session_id = uuid.uuid4().hex + uuid.uuid4().hex
    print(f"[invoke] runtime={runtime_arn}")
    resp = agentcore.invoke_agent_runtime(
        agentRuntimeArn=runtime_arn,
        runtimeSessionId=runtime_session_id,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(payload).encode(),
    )
    body = resp["response"].read()
    print(f"[status] {resp.get('statusCode')}")
    try:
        parsed = json.loads(body)
        print("[reply]", parsed.get("reply"))
        print("[toolCalls]", json.dumps(parsed.get("toolCalls"), indent=2)[:1500])
    except Exception:
        print("[raw]", body.decode(errors="replace")[:2000])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else env.agent_runtime_arn())
