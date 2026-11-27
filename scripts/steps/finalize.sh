#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Take a fresh `npm run deploy` — the session's starting point — to the end state the session builds
# live, by running the same steps, one script per step (scripts/steps/). Open a step's script to see
# exactly what that step does; in the session, some of them are console clicks instead.
#
#   npm run deploy && npm run finalize        # or: scripts/steps/finalize.sh
#
set -euo pipefail
cd "$(dirname "$0")/../.."

scripts/session/capture_values.sh /tmp/oc.env
source /tmp/oc.env

scripts/steps/create_gateway.sh       # Steps 2a + 2c  Cognito inbound, the interceptor  (live: console)
scripts/steps/add_openapi_target.sh   # Step 2b  the app's OpenAPI, four tools of six   (live: console)
scripts/steps/create_runtime.sh       # Step 4   the agent on Runtime                   (live: console)

echo "done: Assist comes online by itself — open $ASSIST_URL"
