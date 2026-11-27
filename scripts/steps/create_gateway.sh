#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Steps 2a and 2c — the Gateway: Cognito as its inbound identity provider, and the interceptor on both
# sides of every call. In the session: the console's Create Gateway form takes all of it at once.
#   REQUEST   relays the rep's own token to the app, and sets the refund's Idempotency-Key
#   RESPONSE  narrows the customer's contact fields before the model sees them
# Only a token issued to the OrderDesk app client gets in; which tools it then reaches is Step 2b's.
source "$(dirname "$0")/_common.sh"
if [ -n "$(gateway_id)" ]; then
  echo "a Gateway named $GATEWAY_NAME exists: scripts/session/rearm_livecoding.sh --delete-only removes it" >&2
  exit 1
fi
# As the console form sets it: one entry per direction, and its default MCP version. Only the
# request side needs the headers: without passRequestHeaders the interceptor sees no token, and the
# app answers 401.
FN="{\"lambda\":{\"arn\":\"$INTERCEPTOR_ARN\"}}"
GATEWAY_ID="$(aws bedrock-agentcore-control create-gateway \
  --name "$GATEWAY_NAME" \
  --role-arn "$GATEWAY_ROLE_ARN" \
  --protocol-type MCP \
  --protocol-configuration '{"mcp":{"supportedVersions":["2025-11-25"]}}' \
  --authorizer-type CUSTOM_JWT \
  --authorizer-configuration "{\"customJWTAuthorizer\":{\"discoveryUrl\":\"$DISCOVERY_URL\",\"allowedClients\":[\"$CLIENT_ID\"]}}" \
  --interceptor-configurations "[{\"interceptor\":$FN,\"interceptionPoints\":[\"REQUEST\"],\"inputConfiguration\":{\"passRequestHeaders\":true}},{\"interceptor\":$FN,\"interceptionPoints\":[\"RESPONSE\"],\"inputConfiguration\":{\"passRequestHeaders\":false}}]" \
  --exception-level DEBUG \
  --query gatewayId --output text)"
wait_ready "Gateway $GATEWAY_ID" \
  aws bedrock-agentcore-control get-gateway --gateway-identifier "$GATEWAY_ID" --query status --output text
gateway_readback "$GATEWAY_ID"
echo "export GATEWAY_ID=$GATEWAY_ID"
echo "export AGENTCORE_GATEWAY_MCP_URL=$(aws bedrock-agentcore-control get-gateway \
  --gateway-identifier "$GATEWAY_ID" --query gatewayUrl --output text)"
