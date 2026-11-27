# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Verify short-term AgentCore Memory context within one Assist conversation.

Invokes AgentCore Runtime twice with the SAME Cognito access token, application ``conversationId``,
and AWS ``runtimeSessionId``. Each Runtime request has a distinct ``turnId``. The application maps the
verified rep subject ID (Cognito ``sub``) to the Memory ``actor_id`` boundary and ``conversationId`` to
Memory ``session_id``; no caller-supplied ``repSubjectId`` crosses the Runtime payload. If turn 2's
answer reflects turn 1, short-term Memory context (``get_last_k_turns``) is working end to end.
Long-term semantic recall under the rep namespace across different conversations is configured but
populates asynchronously, so it is validated separately in an end-to-end run. Live customer complaint
history comes from the tickets tool, not Memory.

Region comes from AWS_REGION (default us-west-2); pool/client ids and the demo-user secret come from
the stack outputs; the default Runtime ARN is $RUNTIME_ARN or found by name (see _demo_env.py):

  env -u AWS_PROFILE ... AWS_REGION=us-west-2 services/agent/.venv/bin/python \
      scripts/verify/verify_memory.py [agentRuntimeArn]
"""

import json
import sys
import uuid

import _demo_env as env

REFUND_SECRET = env.refund_secret_name()

agentcore = env.client("bedrock-agentcore")


def _invoke(arn, access_token, conversation_id, runtime_session_id, user_message):
    resp = agentcore.invoke_agent_runtime(
        agentRuntimeArn=arn,
        # AWS Runtime API field; stable for both turns in this conversation.
        runtimeSessionId=runtime_session_id,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(
            {
                "userMessage": user_message,
                "accessToken": access_token,
                "conversationId": conversation_id,
                "turnId": uuid.uuid4().hex,
            }
        ).encode(),
    )
    return json.loads(resp["response"].read()).get("reply", "")


def main(arn):
    with env.admin_password_auth_enabled():
        access_token = env.access_token(REFUND_SECRET)
    conversation_id = "mem-" + uuid.uuid4().hex
    runtime_session_id = uuid.uuid4().hex + uuid.uuid4().hex
    fact = (
        "Please remember for this case: customer Martha Rivera said order 10473 arrived three "
        "days late and they were frustrated about the delay."
    )
    print("[turn 1] stating a fact...")
    r1 = _invoke(arn, access_token, conversation_id, runtime_session_id, fact)
    print("  reply:", r1[:300])
    print("[turn 2] asking the agent to recall it (same conversation)...")
    r2 = _invoke(
        arn,
        access_token,
        conversation_id,
        runtime_session_id,
        "Without using any tools, what was this customer upset about? Answer from our conversation.",
    )
    print("  reply:", r2[:400])
    recalled = any(w in r2.lower() for w in ["late", "delay", "frustrat", "10473"])
    print(f"\n[RESULT] short-term recall {'OK' if recalled else 'NOT DETECTED'}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else env.agent_runtime_arn())
