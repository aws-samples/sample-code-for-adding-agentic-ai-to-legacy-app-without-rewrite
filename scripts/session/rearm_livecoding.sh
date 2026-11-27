#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Put a deploy back where the session starts, or delete what a session built.
#
#   scripts/session/rearm_livecoding.sh                # reset between sessions
#   scripts/session/rearm_livecoding.sh --delete-only  # delete live-built resources before teardown
#
# Re-arm: (1) delete every Runtime/Gateway with the session's exact names and the Runtime log groups;
# (2) clear Memory content; (3) reset order 10473. --delete-only performs step 1. All discovery and
# credential/account checks finish before the first delete, so an inspection failure changes nothing.
set -euo pipefail

MODE="${1:-rearm}"
case "$MODE" in
  rearm | --delete-only) ;;
  *)
    echo "usage: $0 [--delete-only]" >&2
    exit 2
    ;;
esac

if [ "${ORDERDESK_APP_NAME:-orderdesk}" != orderdesk ]; then
  echo "re-arm supports only ORDERDESK_APP_NAME=orderdesk; no changes made" >&2
  exit 2
fi

source "$(dirname "$0")/_aws_context.sh"
cd "$(dirname "$0")/../.."

STACK=orderdesk-agentcore
RUNTIME_NAME=orderdesk_runtime
GATEWAY_NAME=orderdesk-gateway
ERR_FILE="$(mktemp "${TMPDIR:-/tmp}/orderdesk-rearm.XXXXXXXX")"
trap 'rm -f "$ERR_FILE"' EXIT

aws_reason() {
  local message
  message="$(<"$ERR_FILE")"
  case "$message" in
    *ExpiredToken*) echo "ExpiredToken" ;;
    *AccessDenied*) echo "AccessDenied" ;;
    *InvalidClientTokenId* | *UnrecognizedClient*) echo "InvalidCredentials" ;;
    *Unable\ to\ locate\ credentials* | *NoCredentials*) echo "NoCredentials" ;;
    *ValidationError*"does not exist"*) echo "NotFound" ;;
    *) echo "AWSClientOrTransportFailure" ;;
  esac
}

# Verify the same credential context every later read/delete inherits.
if ! CALLER_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>"$ERR_FILE")"; then
  echo "cannot verify AWS account ($(aws_reason)); no changes made" >&2
  exit 1
fi
if ! [[ "$CALLER_ACCOUNT" =~ ^[0-9]{12}$ ]]; then
  echo "invalid AWS account returned by STS; no changes made" >&2
  exit 1
fi
if [ -n "${ORDERDESK_EXPECTED_ACCOUNT_ID:-}" ] && \
   [ "$CALLER_ACCOUNT" != "$ORDERDESK_EXPECTED_ACCOUNT_ID" ]; then
  echo "caller account $CALLER_ACCOUNT does not match ORDERDESK_EXPECTED_ACCOUNT_ID; no changes made" >&2
  exit 1
fi

STACK_EXISTS=0
STACK_ID=""
STACK_STATUS=""
MEMORY_ID=""
if STACK_JSON="$(aws cloudformation describe-stacks --stack-name "$STACK" --output json 2>"$ERR_FILE")"; then
  STACK_EXISTS=1
  read -r STACK_ID STACK_STATUS MEMORY_ID <<< "$(python3 -c '
import json, sys
stack = json.load(sys.stdin)["Stacks"][0]
outputs = {item["OutputKey"]: item.get("OutputValue", "") for item in stack.get("Outputs", [])}
print(stack["StackId"], stack["StackStatus"], outputs.get("MemoryId", ""))
' <<< "$STACK_JSON")"
else
  reason="$(aws_reason)"
  if [ "$reason" != NotFound ]; then
    echo "cannot inspect $STACK ($reason); no changes made" >&2
    exit 1
  fi
fi

if [ "$STACK_EXISTS" = 1 ]; then
  STACK_ACCOUNT="$(printf '%s' "$STACK_ID" | cut -d: -f5)"
  if [ "$STACK_ACCOUNT" != "$CALLER_ACCOUNT" ]; then
    echo "stack/account mismatch; no changes made" >&2
    exit 1
  fi
  case "$STACK_STATUS" in
    CREATE_COMPLETE | UPDATE_COMPLETE) ;;
    *)
      echo "$STACK is $STACK_STATUS; wait or repair it before re-arm; no changes made" >&2
      exit 1
      ;;
  esac
  if [ "$MODE" = rearm ] && [ -z "$MEMORY_ID" ]; then
    echo "$STACK has no MemoryId output; no changes made" >&2
    exit 1
  fi
elif [ "$MODE" = rearm ]; then
  echo "$STACK was not found in account $CALLER_ACCOUNT, region $AWS_REGION; no changes made" >&2
  exit 1
elif [ "${ORDERDESK_EXPECTED_ACCOUNT_ID:-}" != "$CALLER_ACCOUNT" ]; then
  echo "stack already absent: set ORDERDESK_EXPECTED_ACCOUNT_ID=$CALLER_ACCOUNT to confirm --delete-only; no changes made" >&2
  exit 1
fi

PY=services/agent/.venv/bin/python
if [ "$MODE" = rearm ] && [ ! -x "$PY" ]; then
  echo "no $PY: create the agent venv before re-arm; no changes made" >&2
  exit 1
fi

# Read-only plan. Any failure here exits before the first delete.
if ! RUNTIME_IDS="$(aws bedrock-agentcore-control list-agent-runtimes \
    --query "agentRuntimes[?agentRuntimeName=='$RUNTIME_NAME'].agentRuntimeId" \
    --output text 2>"$ERR_FILE")"; then
  echo "cannot inspect Runtimes ($(aws_reason)); no changes made" >&2
  exit 1
fi
if ! GATEWAY_IDS="$(aws bedrock-agentcore-control list-gateways \
    --query "items[?name=='$GATEWAY_NAME'].gatewayId" --output text 2>"$ERR_FILE")"; then
  echo "cannot inspect Gateways ($(aws_reason)); no changes made" >&2
  exit 1
fi

TARGET_GATEWAYS=()
TARGET_IDS=()
for gw in $GATEWAY_IDS; do
  if ! targets="$(aws bedrock-agentcore-control list-gateway-targets \
      --gateway-identifier "$gw" --query "items[].targetId" --output text 2>"$ERR_FILE")"; then
    echo "cannot inspect targets of Gateway $gw ($(aws_reason)); no changes made" >&2
    exit 1
  fi
  for target in $targets; do
    TARGET_GATEWAYS+=("$gw")
    TARGET_IDS+=("$target")
  done
done

if ! LOG_GROUPS="$(aws logs describe-log-groups \
    --log-group-name-prefix "/aws/bedrock-agentcore/runtimes/$RUNTIME_NAME-" \
    --query "logGroups[].logGroupName" --output text 2>"$ERR_FILE")"; then
  echo "cannot inspect Runtime log groups ($(aws_reason)); no changes made" >&2
  exit 1
fi

printf 're-arm preflight: account %s · region %s · profile %s · %s Runtime(s) · %s Gateway(s)\n' \
  "$CALLER_ACCOUNT" "$AWS_REGION" "$AWS_PROFILE" \
  "$(wc -w <<< "$RUNTIME_IDS" | tr -d ' ')" "$(wc -w <<< "$GATEWAY_IDS" | tr -d ' ')"

# --- 1. Delete resources built during the session -----------------------------------------------
for rid in $RUNTIME_IDS; do
  aws bedrock-agentcore-control delete-agent-runtime --agent-runtime-id "$rid" >/dev/null
  echo "deleted Runtime $rid"
done

for i in "${!TARGET_IDS[@]}"; do
  aws bedrock-agentcore-control delete-gateway-target \
    --gateway-identifier "${TARGET_GATEWAYS[$i]}" --target-id "${TARGET_IDS[$i]}" >/dev/null
  echo "deleted target ${TARGET_IDS[$i]} of Gateway ${TARGET_GATEWAYS[$i]}"
done

for gw in $GATEWAY_IDS; do
  for _ in $(seq 1 30); do
    left="$(aws bedrock-agentcore-control list-gateway-targets --gateway-identifier "$gw" \
      --query "length(items)" --output text)"
    [ "$left" = 0 ] && break
    sleep 2
  done
  if [ "$left" != 0 ]; then
    echo "targets of Gateway $gw are still deleting; re-run in a minute" >&2
    exit 1
  fi
  aws bedrock-agentcore-control delete-gateway --gateway-identifier "$gw" >/dev/null
  echo "deleted Gateway $gw"
done

# Names remain reserved while service-side deletes finish.
rt=0
gws=0
for _ in $(seq 1 45); do
  rt="$(aws bedrock-agentcore-control list-agent-runtimes \
    --query "length(agentRuntimes[?agentRuntimeName=='$RUNTIME_NAME'])" --output text)"
  gws="$(aws bedrock-agentcore-control list-gateways \
    --query "length(items[?name=='$GATEWAY_NAME'])" --output text)"
  [ "$rt" = 0 ] && [ "$gws" = 0 ] && break
  sleep 2
done
if [ "$rt" != 0 ] || [ "$gws" != 0 ]; then
  echo "still listed after 90 s: $rt Runtime(s), $gws Gateway(s). Re-run in a minute." >&2
  exit 1
fi

if [ "${KEEP_LOGS:-0}" != 1 ]; then
  for lg in $LOG_GROUPS; do
    aws logs delete-log-group --log-group-name "$lg"
    echo "deleted log group $lg"
  done
fi

if [ "$MODE" = --delete-only ]; then
  echo "done: nothing the session built is left"
  exit 0
fi

# --- 2. Clear Memory content; 3. reset demo data ------------------------------------------------
"$PY" scripts/session/reset_memory.py "$MEMORY_ID"
scripts/session/reset_demo_data.sh

echo "done: re-armed. Run scripts/session/capture_values.sh, then source /tmp/oc.env."
