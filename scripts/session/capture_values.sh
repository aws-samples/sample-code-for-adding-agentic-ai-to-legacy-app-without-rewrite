#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Capture the values sheet for the live-coding session into /tmp/oc.env (or the path given as $1).
#
#   scripts/session/capture_values.sh            # after `npm run deploy`, before the session
#   source /tmp/oc.env                   # in the terminal you run the session from
#
# Every looked-up value is a CloudFormation stack output, never from an account-wide list, so a second
# environment in the same account cannot leak in. The sheet is validated before it is written: a value
# that is empty, "None", or spans more than one line fails the run. The step scripts
# (scripts/steps/*.sh) read these same names.
#
# Needs: AWS credentials for the target account, the AWS CLI v2. Uses no secrets; the demo passwords
# stay in Secrets Manager and are never read here.
set -euo pipefail

OUT="${1:-/tmp/oc.env}"
# A failed refresh must not leave an older sheet looking current.
rm -f "$OUT"
# Use the same explicit profile/Region context as every live-session script.
source "$(dirname "$0")/_aws_context.sh"
REGION="$AWS_REGION"

output() { # output <stack> <OutputKey>
  aws cloudformation describe-stacks --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}

# --- inbound JWT config for the Gateway (Step 2a) ---
USER_POOL_ID="$(output orderdesk-auth UserPoolId)"
CLIENT_ID="$(output orderdesk-auth UserPoolClientId)"
DISCOVERY_URL="https://cognito-idp.$REGION.amazonaws.com/$USER_POOL_ID/.well-known/openid-configuration"
# --- the OpenAPI the Gateway ingests, and the base URL the target calls (Step 2b) ---
LEGACY_APPLICATION_URL="$(output orderdesk-legacy-app LegacyApplicationUrl)"
LEGACY_APPLICATION_OPENAPI_URL="$(output orderdesk-legacy-app LegacyApplicationOpenApiUrl)"
# --- the roles and the interceptor the console forms and Step 2c need ---
GATEWAY_ROLE_ARN="$(output orderdesk-agentcore GatewayRoleArn)"
INTERCEPTOR_ARN="$(output orderdesk-agentcore InterceptorArn)"
RUNTIME_ROLE_ARN="$(output orderdesk-agentcore AgentRuntimeRoleArn)"
# --- what the Runtime is built from (Step 4): a content-hash-tagged image, the Memory, the model ---
AGENT_IMAGE_URI="$(output orderdesk-agentcore AgentImageUri)"
MEMORY_ID="$(output orderdesk-agentcore MemoryId)"
MODEL_ID="${MODEL_ID:-us.anthropic.claude-sonnet-4-6}"
# --- the Invoke API and its worker (the kill switch is the worker's reserved concurrency) ---
INVOKE_API_URL="$(output orderdesk-agentcore InvokeApiUrl)"
INVOKE_WORKER_FN="$(output orderdesk-agentcore InvokeWorkerFunctionName)"
# --- the two SPAs you open in the session ---
ASSIST_URL="$(output orderdesk-assist-frontend AssistUrl)"
LEGACY_CONSOLE_URL="$(output orderdesk-legacy-frontend LegacyConsoleUrl)"

NAMES=(REGION USER_POOL_ID CLIENT_ID DISCOVERY_URL LEGACY_APPLICATION_URL
  LEGACY_APPLICATION_OPENAPI_URL GATEWAY_ROLE_ARN INTERCEPTOR_ARN RUNTIME_ROLE_ARN
  AGENT_IMAGE_URI MEMORY_ID MODEL_ID INVOKE_API_URL INVOKE_WORKER_FN ASSIST_URL
  LEGACY_CONSOLE_URL)

bad=0
for name in "${NAMES[@]}"; do
  value="${!name}"
  if [ -z "$value" ]; then
    echo "  !! EMPTY:      $name" >&2
    bad=1
  elif [[ "$value" == *None* ]]; then
    echo "  !! None:       $name = $value" >&2
    bad=1
  elif [[ "$value" == *$'\n'* ]]; then
    echo "  !! MULTI-LINE: $name (a lookup matched more than one resource)" >&2
    bad=1
  fi
done
if [ "$bad" -ne 0 ]; then
  echo "FIX THE ABOVE AND RE-RUN — $OUT was not written" >&2
  exit 1
fi

# printf %q so the file is safe to `source` whatever the values contain, in bash or zsh.
: >"$OUT"
for name in "${NAMES[@]}"; do
  printf 'export %s=%q\n' "$name" "${!name}" >>"$OUT"
done
# REGION once more, under the name the AWS CLI reads: a plain `aws` call in a terminal that sourced
# the sheet then goes to the demo's region, not to the profile's default region.
printf 'export AWS_REGION=%q\n' "$REGION" >>"$OUT"
echo "values sheet OK: ${#NAMES[@]} values in $OUT, plus AWS_REGION"
