# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Shared by the step scripts in this directory: the values sheet, the names, five small helpers.
# Sourced, never run. Not shown in the session: each step's own script holds the call that matters.
set -euo pipefail

# Use the same explicit profile/Region context as the session/reset scripts.
source "$(dirname "${BASH_SOURCE[0]}")/../session/_aws_context.sh"
: "${CLIENT_ID:?source /tmp/oc.env first (scripts/session/capture_values.sh writes it)}"

# The fixed names the session builds under. The worker finds the Runtime by RUNTIME_NAME, and its
# invoke permission is scoped to it; TARGET_NAME is the tool-name prefix. openapi_support.py keeps
# its own copy for the operationId budget: change both together.
GATEWAY_NAME=orderdesk-gateway
TARGET_NAME=orderdesk-api-target
RUNTIME_NAME=orderdesk_runtime

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
PY="${PY:-services/agent/.venv/bin/python}"

# The first id listed under a name, or "" if there is none. The query is applied per page, so it
# prints matches only and the first line is taken here.
first() { tr '\t' '\n' | grep -v '^$' | head -n 1 || true; }
gateway_id() {
  aws bedrock-agentcore-control list-gateways \
    --query "items[?name=='$GATEWAY_NAME'].gatewayId" --output text | first
}
runtime_id() {
  aws bedrock-agentcore-control list-agent-runtimes \
    --query "agentRuntimes[?agentRuntimeName=='$RUNTIME_NAME'].agentRuntimeId" --output text | first
}

# The readback create_gateway.sh prints, and it reads a console-made Gateway too: inbound auth, the
# interceptor's points and request headers (the console's page doesn't show those), the exception level.
gateway_readback() {
  aws bedrock-agentcore-control get-gateway --gateway-identifier "$1" \
    --query '{auth:authorizerType,points:interceptorConfigurations[].interceptionPoints[],headers:interceptorConfigurations[].inputConfiguration.passRequestHeaders,exceptionLevel:exceptionLevel}' \
    --output json
}
# An OpenAPI file as a Gateway target configuration, inline.
inline_openapi() {
  python3 -c 'import json,sys; print(json.dumps({"mcp":{"openApiSchema":{"inlinePayload":open(sys.argv[1]).read()}}}))' "$1"
}

# wait_ready <what> <command printing a status>: poll until READY; stop on a failed status.
wait_ready() {
  local what="$1" status=""
  shift
  for _ in $(seq 1 90); do
    status="$("$@")"
    case "$status" in
      READY) echo "$what: READY"; return 0 ;;
      *FAIL* | *UNSUCCESSFUL*) echo "$what: $status" >&2; return 1 ;;
    esac
    sleep 2
  done
  echo "$what: still $status after 3 minutes" >&2
  return 1
}
