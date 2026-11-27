# scripts/

Local, admin-run helpers around the **deployed** OrderDesk system. `cdk deploy` neither needs nor runs
them. Grouped by purpose:

| Folder     | Purpose                                                                                 |
| ---------- | --------------------------------------------------------------------------------------- |
| `steps/`   | The build the session performs live, one script per step, and `finalize.sh` to run them |
| `session/` | Around a session: the values sheet, the re-arm, the Memory and demo-data resets         |
| `verify/`  | Live checks against a deployed stack, the tool lister, the model comparison             |
| `quality/` | Offline repo checks: `dev-checks.sh` (`npm run checks`)                                 |
| `tests/`   | pytest for the spec normalizer: `.venv-infra/bin/python -m pytest scripts/tests`        |

## `steps/` — the build, as CLI calls

`npm run deploy` deploys the session's starting point; `npm run finalize` (`steps/finalize.sh`) takes it
to the end state the session builds: it writes the values sheet with `session/capture_values.sh`,
sources it, and runs the step scripts in order: the Gateway, its target, the Runtime.

| Script                  | Step    | What it does                                                                                                                                                                                                                                                                                                                                                                                     |
| ----------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `create_gateway.sh`     | 2a + 2c | Creates AgentCore Gateway `orderdesk-gateway` in one `create-gateway`: Cognito as its inbound JWT authorizer (only the OrderDesk app client's access tokens), MCP version `2025-11-25`, and one interceptor Lambda registered at REQUEST (`passRequestHeaders: true`) and RESPONSE (`false`), with `--exception-level DEBUG`. Waits for READY, then prints a `get-gateway` readback.             |
| `add_openapi_target.sh` | 2b      | Runs `normalize_openapi.py`, then creates `orderdesk-api-target`, the single OrderDesk OpenAPI-backed MCP target, with no outbound credential: MCP is the AgentCore Gateway-facing protocol, REST API is the console category, and the OpenAPI schema generates four tools. It is not an API Gateway REST API or HTTP passthrough target.                                                        |
| `create_runtime.sh`     | 4       | Creates AgentCore Runtime `orderdesk_runtime` from `$AGENT_IMAGE_URI`, with IAM inbound authorization and three environment variables. Once it is READY, Assist comes online at its next check.                                                                                                                                                                                                  |
| `normalize_openapi.py`  | 2b      | Writes the app's OpenAPI, made Gateway-ready (scalar unions collapsed, operation ids shortened under the 64-character tool-name limit, `servers` set) and cut down to the four operations in its `ALLOW`, default `/tmp/orderdesk-openapi.json`. Prints all six of the app's operations, writes marked `WRITE`, the two it leaves out marked "left out". `openapi_support.py` holds its helpers. |
| `_common.sh`            | —       | Sourced by the step scripts: the values-sheet check, the fixed names, a READY waiter.                                                                                                                                                                                                                                                                                                            |

In the facilitated session, AgentCore Gateway and AgentCore Runtime are built in the AgentCore
console (Steps 2a to 2c are one **Create Gateway** form and one **Create** action), and the matching
script is the fallback if a form errors; Step 2b runs `normalize_openapi.py` in the terminal and pastes
the generated OpenAPI schema into the form. The scripts run Python with
`services/agent/.venv/bin/python` unless `PY` is set.

## `session/` — before, between and after sessions

| Script                | What it does                                                                                                                                                                                                                                                                          |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `_aws_context.sh`     | Sourced AWS context: selects `ORDERDESK_AWS_PROFILE`/explicit `AWS_PROFILE` (default `default`) and `ORDERDESK_AWS_REGION` (default `us-west-2`), removing ambient static credentials that would override the profile.                                                                |
| `capture_values.sh`   | Removes any old sheet, then writes `/tmp/oc.env`: 16 validated values, 13 from stack outputs. `MODEL_ID` defaults to `us.anthropic.claude-sonnet-4-6`. Reads no secrets.                                                                                                              |
| `check_livecoding.py` | Read-only “where am I?” check for any point in the CodeTalk. Infers the durable stage, validates stacks, Memory, Gateway/target, roles, interceptor headers, Runtime and worker, then prints only state plus `FIX`/`WAIT` hints.                                                      |
| `rearm_livecoding.sh` | Fail-closed reset: verifies profile/Region/account/stack and discovers every delete target first; then deletes Runtime/Gateway/log groups, resets Memory and demo data. Errors name the real AWS failure and change nothing during preflight. `--delete-only` performs deletion only. |
| `reset_memory.py`     | Deletes every Memory event and long-term record; keeps the Memory and its strategy.                                                                                                                                                                                                   |
| `reset_demo_data.sh`  | Runs the app's own `python -m app.seed reset` (every refund on order 10473 deleted, the seed re-applied) as a one-off ECS task of the legacy app's service, and fails on a non-zero exit. About two minutes, most of it the task starting.                                            |

Run the checker from the repository root whenever the stage state is uncertain:

```bash
services/agent/.venv/bin/python scripts/session/check_livecoding.py
```

It calls only read APIs: STS caller identity, CloudFormation stack descriptions, AgentCore control-plane
list/get operations, and Lambda concurrency readback. It does not invoke the Gateway or Runtime, mint a token, or change a
resource. Exit `0` means the observed checkpoint is consistent (including a resource still creating),
`1` means a `FIX` blocker, and `2` means one or more checks could not be inspected. The `now` value is
sometimes a range because spoken/demo-only steps leave no control-plane marker.

## `verify/` — live checks

Checks against the deployed stack, to run before a session or to diagnose one. They mint the demo reps'
tokens by switching an admin sign-in flow on the Cognito app client on and back off (in a `finally`), so
they need admin credentials.

| Script                    | What it checks                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `verify_gateway_relay.py` | Step 3: through Gateway, the legacy CloudFront VPC-origin endpoint and the console's same-origin proxy, Mary's read/refund, John's application 403, response PII redaction, no unauthenticated business access, the full legacy OpenAPI versus the four-tool Gateway allowlist, response headers and server-header suppression. It fails on any regression and creates two real refunds (USD 1.50 through Gateway and USD 1.25 through the console proxy). |
| `list_gateway_tools.py`   | Qualified AgentCore Gateway tool names, with writes marked. It calls no tool, so it is read-only on AgentCore Gateway, but it still switches the app client's password flow on and back off. Use it before a session or to diagnose; it issues no refund.                                                                                                                                                                                                  |
| `verify_demo_flow.py`     | The demo conversation through the Assist Invoke API: no token refused; Mary's one-turn $12 refund (passed on the refund record's `"status": "issued"`); John's 403. Reads each accepted turn with `GET /chat/{turnId}`.                                                                                                                                                                                                                                    |
| `verify_answer_socket.py` | The Assist answer WebSocket path: no token and a bad token refused; Mary's Cognito access token as the `bearer.<token>` subprotocol accepted with `orderdesk.v1`; a turn's answer pushed over the browser WSS connection.                                                                                                                                                                                                                                  |
| `verify_idempotency.py`   | The two-key chain: one submission `Idempotency-Key` across two HTTP attempts is one accepted turn; that submission key with another user message or conversation is 409. Within one turn, the refund `Idempotency-Key` is stable for the same logical refund across tool-call attempts; another amount is another refund. Leaves real refunds on 10473.                                                                                                    |
| `verify_invoke_api.py`    | The Assist Invoke API: unauthenticated and ID-token requests refused, then one access-token turn completed with a tool trace. It exits nonzero on any failed boundary.                                                                                                                                                                                                                                                                                     |
| `verify_runtime.py`       | Invokes AgentCore Runtime directly with `{userMessage, accessToken, conversationId, turnId}` as Mary; prints the reply and model-reported tool trace.                                                                                                                                                                                                                                                                                                      |
| `verify_memory.py`        | Two turns in one conversation: the second uses short-term Memory context from the first. Long-term recall in the rep namespace across conversations is configured but not demonstrated.                                                                                                                                                                                                                                                                    |
| `compare_models.py`       | Model-comparison runner (never during a session): requires explicit, currently supported `--models`; per model, runs the demo's five asks `--runs` times (default 3), resets Memory, grades each ask and reads tokens from CloudWatch. Check current pricing separately. Leaves real refunds on 10473; `session/reset_demo_data.sh` clears them.                                                                                                           |
| `_demo_env.py`            | Shared: Region (`AWS_REGION`, default `us-west-2`), stack prefix (`ORDERDESK_APP_NAME`, default `orderdesk`), every ID and URL from stack outputs, and AgentCore Gateway/Runtime by name. `$AGENTCORE_GATEWAY_MCP_URL`, `$RUNTIME_ARN`, and `$MEMORY_ID` override those lookups.                                                                                                                                                                           |

Most take no arguments; `argv[1]` overrides the looked-up target where it applies. Run them with the
env-clean prefix and the agent venv, which has every dependency in the production lock (including
`websockets`):

```bash
env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION \
    -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN AWS_REGION=us-west-2 \
  services/agent/.venv/bin/python scripts/verify/verify_demo_flow.py
```

Another Region or app name: set `AWS_REGION` and `ORDERDESK_APP_NAME`. A separate venv works too:
`python3.14 -m venv scripts/.venv && scripts/.venv/bin/pip install --require-hashes -r scripts/requirements.lock`.

## `quality/` — offline checks

| Script          | What it does                                                                                                                                                                                            |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dev-checks.sh` | `npm run checks`: the lint, type, test and static-security report in `out/SUMMARY.md`. Reports, never gates (`DEVELOPMENT.md`). `npm run checks:fix` (`--fix`) also applies safe format and lint fixes. |
