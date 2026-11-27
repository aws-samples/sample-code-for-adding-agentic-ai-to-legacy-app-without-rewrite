#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Step 2b — the legacy app, as the Gateway's target: its own OpenAPI document, normalized and cut down
# to the operations in normalize_openapi.py's ALLOW. In the session: the console's Create Gateway
# form, with the file this writes pasted inline. Only the allowed operations become tools.
source "$(dirname "$0")/_common.sh"
GATEWAY_ID="${GATEWAY_ID:-$(gateway_id)}"
"$PY" scripts/steps/normalize_openapi.py /tmp/orderdesk-openapi.json
TARGET_ID="$(aws bedrock-agentcore-control create-gateway-target \
  --gateway-identifier "$GATEWAY_ID" \
  --name "$TARGET_NAME" \
  --target-configuration "$(inline_openapi /tmp/orderdesk-openapi.json)" \
  --query targetId --output text)"
wait_ready "target $TARGET_ID" aws bedrock-agentcore-control get-gateway-target \
  --gateway-identifier "$GATEWAY_ID" --target-id "$TARGET_ID" --query status --output text
