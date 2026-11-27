# Runtime Lambdas

Lambdas that are **part of the running application**: they execute on user requests while the demo is
live, rather than only during deployment.

- **`invoke_api/` — the Assist Invoke API.** One code asset backs an API Gateway HTTP API handler and
  an async worker. The Cognito-JWT-authorized handler accepts a chat submission, records an accepted
  turn keyed by rep subject ID (`sub`) plus the submission `Idempotency-Key`, and invokes the worker
  with `{turn: {turnId, repSubjectId, conversationId, userMessage, accessToken}}`; `GET /chat` reports
  whether the OrderDesk agent is online. The worker claims the turn, derives an identity-bound Runtime
  session ID, and invokes AgentCore Runtime with `{userMessage, accessToken, conversationId, turnId}` —
  deliberately no `repSubjectId`. It writes the result, then pushes it to the rep's Assist answer
  WebSocket connections. Both functions find the Runtime by `AGENT_RUNTIME_NAME`; READY or UPDATING
  counts as online, and a found ARN is cached for 60 seconds per warm environment. Bundled with the
  direct `boto3` pin in `requirements.txt` and its complete hashed graph in `requirements.lock`;
  wired in `infra/lib/agentcore-stack.ts`.
- **`answer_socket/` — the Assist answer WebSocket.** The browser connects to the WSS
  `AnswerWebSocketUrl`; `authorize` verifies the Cognito access token offered as the
  `bearer.<token>` WebSocket subprotocol. On `$connect`, `handler` stores `connectionId → sub` until the
  token expires and answers with `orderdesk.v1`; on `$disconnect`, it removes the connection. The
  worker sends through the separate HTTPS API Gateway WebSocket management endpoint configured as
  `ANSWER_WEBSOCKET_MANAGEMENT_URL`. Its direct `PyJWT[crypto]` pin is in `requirements.txt`, and
  `requirements.lock` supplies the complete hashed graph; wired in `infra/lib/agentcore-stack.ts`.
- **`agentcore_interceptor/` — the AgentCore Gateway interceptor.** One Lambda is registered at REQUEST
  and RESPONSE interception points. The REQUEST policy relays the caller's unchanged Cognito access
  token and derives the refund `Idempotency-Key`; the RESPONSE policy narrows customer contact fields
  and publishes the count removed. `index.py` is the small router shown after Step 3;
  `request_interceptor.py` and `response_interceptor.py` are the two top-to-bottom policy walks in
  Step 2c; `interceptor_support.py` is name-only MCP protocol plumbing; the local `README.md` carries
  the rationale and is excluded from the asset. Standard library only; wired in
  `infra/lib/agentcore-stack.ts`.

Contrast with `../deployment/`, whose Lambdas run **once during `cdk deploy`** and never serve user
traffic. Tests for all three: `.venv-infra/bin/python -m pytest infra/lambdas` from the repository root.
