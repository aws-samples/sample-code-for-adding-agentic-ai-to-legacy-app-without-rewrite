# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Bedrock AgentCore Runtime entrypoint.

Implements the Runtime contract (serves /invocations + /ping on :8080 via BedrockAgentCoreApp).
The Invoke API's worker invokes this with a payload carrying the user's message and exact Cognito
access token; the end-user access token is relayed unchanged in Authorization to the Gateway so the
legacy application's own authorization applies.
"""

import logging
import re

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from .agent import run_agent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()

_TURN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


@app.entrypoint
def invoke(payload: dict, context=None) -> dict:  # noqa: ANN001 (context type is SDK-internal)
    user_message = (payload or {}).get("userMessage")
    if not user_message:
        return {"error": "Missing 'userMessage' in payload"}

    # Prefer the exact end-user access token relayed unchanged by the Invoke API worker;
    # fall back to that same token in the inbound request's Authorization header when present.
    access_token = (payload or {}).get("accessToken")
    if not access_token and context is not None:
        headers = getattr(context, "request_headers", None) or {}
        authorization = headers.get("authorization") or headers.get("Authorization") or ""
        if authorization.lower().startswith("bearer "):
            access_token = authorization[7:]
    if not access_token:
        return {"error": "Missing access token for Gateway authorization"}

    conversation_id = (payload or {}).get("conversationId")
    # The Invoke API's turn ID is mandatory: refund idempotency fails closed without it.
    turn_id = (payload or {}).get("turnId")
    if not isinstance(turn_id, str) or not _TURN_ID_RE.fullmatch(turn_id):
        return {"error": "Missing or invalid 'turnId' in payload"}
    # No rep subject ID is read from the payload: a Runtime invoker could name any rep.
    # run_agent derives it from the access token only after the Gateway has accepted that token.
    logger.info("Handling assist turn (conversation=%s)", conversation_id)
    return run_agent(user_message, access_token, conversation_id, turn_id=turn_id)


if __name__ == "__main__":
    # Bind all interfaces so the AgentCore Runtime infrastructure can reach the container. This is
    # required, not a lapse: the container gets its own network namespace and AgentCore connects
    # from outside it, so binding 127.0.0.1 would make the agent unreachable. Exposure is bounded by
    # IAM on InvokeAgentRuntime (networkMode=PUBLIC, so no security group), not by the bind address.
    # This line contains only the required container bind, so its broad Semgrep suppression cannot
    # conceal another operation.
    app.run(host="0.0.0.0", port=8080)  # nosemgrep  # noqa: S104  # nosec B104
