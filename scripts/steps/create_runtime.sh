#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Step 4 — the agent on AgentCore Runtime, from the image CDK built. In the session: the console.
# Assist comes online by itself once this is READY: the Invoke API finds a Runtime by this name.
source "$(dirname "$0")/_common.sh"
GATEWAY_ID="${GATEWAY_ID:-$(gateway_id)}"
AGENTCORE_GATEWAY_MCP_URL="${AGENTCORE_GATEWAY_MCP_URL:-$(aws bedrock-agentcore-control get-gateway \
  --gateway-identifier "$GATEWAY_ID" --query gatewayUrl --output text)}"

if [ -n "$(runtime_id)" ]; then
  echo "a Runtime named $RUNTIME_NAME exists: scripts/session/rearm_livecoding.sh --delete-only removes it" >&2
  exit 1
fi

# Inbound is IAM (no authorizer): only the Invoke API's worker may invoke it, and it relays the rep's
# token in the payload. Three variables: where the tools are, which model, which memory.
RUNTIME_ID="$(aws bedrock-agentcore-control create-agent-runtime \
  --agent-runtime-name "$RUNTIME_NAME" \
  --agent-runtime-artifact "{\"containerConfiguration\":{\"containerUri\":\"$AGENT_IMAGE_URI\"}}" \
  --role-arn "$RUNTIME_ROLE_ARN" \
  --network-configuration networkMode=PUBLIC \
  --protocol-configuration serverProtocol=HTTP \
  --environment-variables "AGENTCORE_GATEWAY_MCP_URL=$AGENTCORE_GATEWAY_MCP_URL,MODEL_ID=$MODEL_ID,MEMORY_ID=$MEMORY_ID" \
  --query agentRuntimeId --output text)"

wait_ready "Runtime $RUNTIME_ID" aws bedrock-agentcore-control get-agent-runtime \
  --agent-runtime-id "$RUNTIME_ID" --query status --output text
echo "export RUNTIME_ARN=$(aws bedrock-agentcore-control get-agent-runtime \
  --agent-runtime-id "$RUNTIME_ID" --query agentRuntimeArn --output text)"
