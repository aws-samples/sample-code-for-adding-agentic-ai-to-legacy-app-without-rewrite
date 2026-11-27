# AnyCompany OrderDesk — Assist frontend (the "after")

The **modern AI support assist** SPA: React + Vite + TypeScript, Cognito sign-in (PKCE), and a chat
view with an expandable, model-reported tool trace. A support rep investigates orders and issues
refunds in one sentence; the OrderDesk agent calls the unchanged legacy application's existing API by
relaying the rep access token unchanged.

- **Sign-in page:** Cognito's **managed login**, not the classic hosted UI, styled as the OrderDesk
  legacy console (`infra/lib/login-branding/`, applied in `AuthStack`). Assist signs in with the legacy
  application's own app client, and Cognito styles the page per client, so Assist's sign-in looks old.

- **Deployed at:** the root `/` of **its own** CloudFront distribution (its own stack + private
  bucket, separate from the OrderDesk legacy console) — see `infra/lib/assist-frontend-stack.ts`. It has
  no client-side route table, so `defaultRootObject: index.html` is sufficient and the distribution
  needs no CloudFront Function.
- **Backend:** the **Assist Invoke API** (API Gateway HTTP API; handler → worker → AgentCore Runtime →
  AgentCore Gateway → legacy application). `POST /chat` accepts a chat submission as a turn (202 +
  `turnId`), the worker pushes the accepted turn's answer down the **Assist answer WebSocket**, and
  `GET /chat/{turnId}` is the catch-up read. The page never polls. One conversation ID groups many
  turns.
- **npm workspace:** `@orderdesk/assist-frontend` (from the repo root).

## Runtime config (`/config.json`)

Fetched at startup with `cache: 'no-store'` (`src/config.ts`), and served by CloudFront with
`CACHING_DISABLED`, so the same bundle runs in any environment. `AssistFrontendStack` writes it at
deploy; `public/config.json` is the local-dev default, with example values. Public values only, and
every key is required (a missing one is named in the startup error):

| Key                  | Value                                                                               |
| -------------------- | ----------------------------------------------------------------------------------- |
| `region`             | the Cognito Region                                                                  |
| `userPoolId`         | the Cognito user pool                                                               |
| `clientId`           | the SPA's app client (PKCE, no secret)                                              |
| `cognitoDomain`      | the Cognito domain, e.g. `https://orderdesk-<acct>.auth.<region>.amazoncognito.com` |
| `invokeApiUrl`       | the Assist Invoke API chat endpoint (`https://…/chat`)                              |
| `answerWebSocketUrl` | the browser WSS endpoint for the Assist answer WebSocket (`wss://…/live`)           |

Nothing in it says whether the OrderDesk agent is online, so it never changes when AgentCore Runtime
is built.

## Coming online by itself

`GET /chat` answers `{"agent": "online" | "offline"}`: the Assist Invoke API looks for an AgentCore
Runtime named `orderdesk_runtime` that is READY or UPDATING (a Runtime being updated still serves). The page asks with
`cache: 'no-store'`, and the API marks every answer `cache-control: no-store`. While it is offline,
Assist shows **"Connect the agent"** with a **"Check again"** button. It asks again when the rep signs
in, when the window regains focus or the tab becomes visible, and on "Check again" — never on a timer
(`App.tsx`).

Only an explicit answer changes what the page shows. A check that fails (a network error, a non-2xx
answer, a body without `online` or `offline`) is `'unknown'` (`agentStatus` in `api.ts`), and
`useAgentState` keeps the state it has, so a blip while the rep switches tabs leaves the chat and its
conversation on screen. The exception is the very first check, with nothing known yet: a failure there
shows "Connect the agent", so "Check again" is on screen.

Once a Runtime by that name is READY, the composer is there at the next check (the API caches only a
Runtime it found). Delete it, and Assist goes offline at its next check, within about a minute: a found
Runtime is cached for 60 s per warm Lambda environment. A turn sent meanwhile fails as "not connected
yet", because the worker looks the Runtime up again when the invocation gets `ResourceNotFoundException`.

## The Assist answer WebSocket (`src/socket.ts`)

One browser WebSocket connection to `answerWebSocketUrl` while the chat is on screen; it only listens.
The browser uses this WSS URL. The worker separately uses the HTTPS WebSocket management endpoint in
`ANSWER_WEBSOCKET_MANAGEMENT_URL` to push finished turns. A browser cannot put an `Authorization`
header on a WebSocket, and a token in the URL lands in logs, so the page offers two subprotocols,
`orderdesk.v1` and `bearer.<Cognito access token>`; the Assist answer WebSocket's `$connect` authorizer
validates the token (`infra/lambdas/runtime/answer_socket/`) and the server answers with
`orderdesk.v1`.

- The socket is open **before** the POST, and an answer that arrives before the POST's response is kept
  until the page asks for it.
- After a reconnect, the page reads the turn once, in case a push was missed while the socket was down.
- If no push arrives within 100 s, the page reads the turn once. (The server reports a turn as failed
  after its 90 s deadline.)
- A push too big for one message arrives as `{type, turnId, status, fetch: true}`, and the page reads
  `GET /chat/{turnId}` instead.
- At Send time, a socket opened with an older access token is reopened with the current one.

## Submission and refund idempotency keys (`src/api.ts`)

Each **chat submission** (one press of Send) mints a **submission `Idempotency-Key`** with
`crypto.randomUUID()` and sends it as a `POST /chat` header beside `userMessage`, never inside the user
message. If the first HTTP attempt gets no response, the SPA makes one more HTTP attempt with the same
submission key. The Assist Invoke API then returns the accepted turn rather than starting another turn.
If the second HTTP attempt also gets no response, the page shows the unknown-outcome message
("…it may already have acted. Check the order before you ask again."), because the first attempt may
have accepted a turn that is still running.

Downstream, the turn ID derived from the submission key reaches the AgentCore Gateway. The interceptor
creates a separate **refund `Idempotency-Key`**: a stable key per logical refund, repeated across tool
call attempts, derived from the rep subject ID (`sub`), turn ID, qualified Gateway tool name, order,
amount, and currency. Thus one conversation may contain many turns, one Send maps to one accepted turn,
and the same refund repeated inside one turn maps to one refund.

## Develop / build / test (from the repo root)

```bash
npm run dev   -w @orderdesk/assist-frontend   # local dev server (uses public/config.json)
npm run build -w @orderdesk/assist-frontend   # tsc --noEmit + vite build → dist/ (what the deploy ships)
npm run test  -w @orderdesk/assist-frontend   # vitest
npm run lint  -w @orderdesk/assist-frontend   # eslint (flat config)
```

The tests never open a real socket: `src/tests/fakeSocket.ts` is a stand-in WebSocket (`FakeWebSocket`,
which can push a message, drop the connection or refuse to open) and `fakeSocketFactory`, which
`AnswerSocket` takes in place of `new WebSocket`.

## Layout

- `src/` — app code: `App.tsx` (sign-in, the online check), `chat/`, `auth/`, `config.ts`, `api.ts`
  (the Assist Invoke API client), `socket.ts` (the Assist answer WebSocket), `tests/fakeSocket.ts`.
- `public/config.json` — local-dev default config (public values only; the deployed `config.json` is
  written by `AssistFrontendStack`).
- `index.html`, `vite.config.ts`, `tsconfig*.json`, `eslint.config.mjs`.

> The intentionally clunky "before" experience is a **separate** project in its **own** stack and
> distribution: `../legacy-console/`. There is no `/legacy` path — it's a site of its own.
