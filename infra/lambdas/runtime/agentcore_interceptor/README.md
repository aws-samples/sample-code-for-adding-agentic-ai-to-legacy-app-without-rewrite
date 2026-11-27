# One AgentCore Gateway interceptor Lambda — REQUEST and RESPONSE

`index.py` is the entry point for one AgentCore Gateway interceptor Lambda, registered at the REQUEST
and RESPONSE interception points. It only routes by interception point. `request_interceptor.py` owns
the REQUEST policy; `response_interceptor.py` owns the RESPONSE policy; each reads top-to-bottom in the
session's source walk. `interceptor_support.py` contains shared MCP protocol plumbing and is not opened
on stage.

## REQUEST policy — relay the rep access token and supply the refund key

OAuth delegation and OBO **do exist**, but only when a token exchange mints a new token. AgentCore's
schemas offer `TOKEN_EXCHANGE` (RFC 8693 OBO) and
`AUTHORIZATION_CODE` → `USER_FEDERATION` on a connection, and `USER_FEDERATION` on an AgentCore Gateway
tool's `outboundAuth`. Three specific constraints rule those mechanisms out here:

1. **The target type.** This is one **OrderDesk OpenAPI-backed MCP target**: MCP is the AgentCore
   Gateway-facing protocol, **REST API** is the console target category, and the OpenAPI schema
   generates tools. It is not an API Gateway REST API or HTTP passthrough target. AWS's outbound-auth
   table gives an OpenAPI-schema target no auth, the AgentCore Gateway IAM execution role, OAuth, or an
   API key — not JWT passthrough. JWT passthrough is for AgentCore Gateway HTTP targets
   (`targetConfiguration.http`) and forwards a request without protocol translation or tool generation.
   Observed behavior matches the table: with no egress provider the legacy application received no
   `Authorization` and returned 401.
2. **The IdP — not an AWS product limit.** AWS supports OAuth token exchange (OBO) for an
   `openApiSchema` target. It is unavailable here because Amazon Cognito has no token-exchange or
   JWT-bearer grant: `/oauth2/token` answers `unsupported_grant_type`. With a token-exchange-capable IdP,
   the exchange could mint a new token and make this REQUEST relay unnecessary; an actor token could
   also support human-versus-agent attribution.
3. **The legacy application pins its client id.** It does not check `aud`; it checks `client_id`. A
   token exchange mints a new token for the agent's client, and the legacy application refuses it.

The implementation therefore uses **access-token relay**, unchanged: the REQUEST policy receives the
already-validated Cognito access token in `Authorization` and returns that same value as the target's
outbound `Authorization` header. This is not OAuth OBO, delegated identity, or token delegation because
no new token is minted. AgentCore Gateway's inbound `customJWTAuthorizer` validates it first; the legacy
application validates it again and enforces `cognito:groups`, so a missing token fails closed with the
legacy application's own 401. The token value is never logged.

### The refund `Idempotency-Key`

The app's refund endpoint requires an `Idempotency-Key` header; the OpenAPI-derived tool schema marks it
optional, so the model usually omits it and the app returns 400. The interceptor sets a key as a
**tool argument** (the Gateway maps it onto the header through the OpenAPI header parameter). Writing it
into `transformedGatewayRequest.headers` would not work: every header except `Authorization` must be
allowlisted on the target to propagate. A key already in the arguments is replaced, in any casing:
through the Gateway only the model can put one there (the app's refund response carries no key to
copy), and a model-made key is the thing the interceptor exists to keep out.

The two keys have different jobs. A **submission `Idempotency-Key`** starts at one chat submission:
the Assist SPA mints it once per Send, reuses it only for a second HTTP attempt after a lost response,
and the Assist Invoke API derives `turnId` from the rep subject ID plus that key. The accepted turn then
travels to AgentCore Runtime and on every AgentCore Gateway tool call as `X-OrderDesk-Turn-Id`.

For a refund tool call, `_refund_idempotency_key` creates a separate **refund `Idempotency-Key`**: a
stable key per logical refund, repeated across tool-call attempts. The seed includes the rep subject ID
(`sub`), turn ID, **qualified Gateway tool name**, order, amount, and currency. In this target taxonomy,
`post_orders_refunds` is the OpenAPI operation ID and
`orderdesk-api-target___post_orders_refunds` is the qualified Gateway tool name; a UI may display only
the operation-ID suffix. `_rep_subject_from_authorization` reads `sub` from the already-validated rep
access token; it does not re-verify or authorize the token. The free-text reason is intentionally absent
because a model can reword it, and the legacy application's replay check compares the same logical-refund
fields. A repeated call therefore receives the original refund, including the original reason.

- The same refund in the same turn (a retried or repeated tool call, a reworded reason) carries the same
  key, and the app, which keeps keys `UNIQUE(order_id, idempotency_key)`, returns the original refund
  (200). The app answers the same key with a different amount or currency with a 409, which calls that
  all come through here cannot produce: the amount and currency are in the key.
- A different refund (another order or amount) gets its own key, and a new Send is a new turn with a new
  key, so two genuine refunds both go through.
- A call with no turn ID, a malformed one, or no `sub` is rejected as an MCP tool error before the
  target runs. A random fallback would make a repeated write look new and silently remove the refund's
  retry protection. Direct Gateway clients, including the Step 3 verification script, therefore supply
  a valid stand-in turn ID.
- Two refunds of the same amount on the same order, asked for in one Send, are one refund: the
  trade-off of leaving the reason out. Ask for them in two messages.

Two limits. A re-run **turn** is a second model decision, which no key can make identical, so the
retries that would re-run a turn stay off: the worker's async retries are 0 and an event older than 90 s
is dropped (`maxEventAge`), its Runtime client makes one attempt (`total_max_attempts: 1`), and a
duplicate delivery stops at the worker's conditional claim. And the derivation is a plain hash of values
that are not secret: the turn ID is what the browser receives and what appears in
`GET /chat/{turnId}`, and a rep's `sub` is in every token they present. So another rep with refund rights
who knew Mary's `sub` and her turn ID could compute her refund key and POST it to the app directly
before her refund call (through the Gateway, `request_interceptor.py` replaces it with a key derived
from
their own `sub`). The app looks a key up per order, whoever created the row, so it would then replay
their refund to Mary's call, the row naming them, or answer hers with a 409 if they used another amount.
Production would derive the key as an HMAC over a secret the interceptor holds, so that no refund key
can be computed outside it. `scripts/verify/verify_idempotency.py` checks the current chain against a
deployed stack, including a reworded reason and another amount in one turn.

## RESPONSE policy — remove what the legacy application returns but the model must not receive

`GET /orders/{id}` embeds the whole customer record — name, email, phone, street address — because the
legacy console shows it with the order, behind a "Customer details…" button. That is not fine for a
model, for two reasons that hold even though the caller (a support rep) is authorised to see all of it:

1. **A model is a repeater, and one of the things it repeats into is durable storage.** `Memory.record`
   persists the **turn** — the rep's message and the model's reply — not the tool result, so a contact
   field reaches Memory only if the model mentions it. But "her contact email is …" is an ordinary,
   helpful sentence, and Memory's semantic strategy then extracts and keeps it across sessions.
2. **The task does not need it.** "Is this order late, and should it be refunded?" is answered by
   status, dates and amounts. Unused input is pure liability.

The interceptor keeps `id` and `name` and replaces the contact fields with `[redacted]`. A marker rather
than a deletion: the model can see a value was withheld instead of inferring the field is empty, and the
agent's system prompt tells it to send the rep to the console.

**Scope, stated honestly.** This is a targeted **blocklist**: named contact fields only inside an
object reached through a key literally named `customer`. A renamed or sibling container
(`billingContact`, `shipTo`) is missed entirely, with all of its fields. A production policy inverts it
into a per-tool allowlist of the fields the agent may receive. And it narrows one tool:
`get_tickets` returns up to 2,000 characters per ticket that a customer wrote, which this does not touch;
the seeded tickets happen to contain no contact data, which is a property of the fixture, not a
control.

**It fails open, so it reports.** If the payload shape stops matching, the response still reaches the
caller with the contact fields in it. `response_interceptor.py`'s `_emit_redaction_metric` publishes
`ContactFieldsRedacted` on every
response; alarm on it hitting **zero while traffic continues**, not on errors. The metric has **no
dimensions**, so a quiet period and a broken redactor are the same number: dimension it by tool, or pair
it with the Gateway's per-tool `Invocations` metric, before you rely on that alarm.

`created_by` on a refund is deliberately **not** redacted. It stores the legacy application's
selected Cognito username claim (falling back only as implemented), which is distinct from the rep
subject ID (`sub`) and must not be assumed equal to it. Through access-token relay, this field proves
containment within the signed-in rep's rights; it does not distinguish a human action from an agent
action and therefore does not provide human-versus-agent attribution.

## The contract, and where the docs mislead

```text
REQUEST  in : {"interceptorInputVersion":"1.0","mcp":{"gatewayRequest":{"headers":{...},"body":{...}}}}
         out: {"interceptorOutputVersion":"1.0","mcp":{"transformedGatewayRequest":{
               "headers":{"Authorization":"<inbound bearer>"},"body":<possibly-adjusted body>}}}
RESPONSE in : ... plus {"gatewayResponse":{"statusCode":200,"headers":{...},"body":{...}}}
         out: {"interceptorOutputVersion":"1.0","mcp":{"transformedGatewayResponse":{
               "statusCode":200,"body":<redacted body>}}}
```

- **Route on the value of `gatewayResponse`, not on whether the key exists.** The devguide says the
  field "is not present for request interceptors"; in observed payloads the key is **always** present
  and is `null` on a REQUEST. A `"gatewayResponse" in mcp` test routes every request down the response
  path, silently: the token is never relayed and the app answers 401.
- **Return a `transformedGatewayResponse` from the REQUEST path only to fail closed.** It short-circuits
  the Gateway and skips the app. Missing or invalid refund context uses that behavior deliberately to
  return an MCP tool error without risking an unprotected write; valid requests return only a
  `transformedGatewayRequest`.
- **Two documented conveniences are HTTP-target only** (they sit under _Interceptors for HTTP targets_
  on the devguide page). For an MCP target — which an OpenAPI-built target is — the RESPONSE
  interceptor's return value _is_ the response:
  - "return an empty object to pass through unchanged" → the caller gets `200` with body `{}`, and the
    MCP client fails to parse it;
  - "omit a field and the original is used" → omitting `statusCode` fails the call with
    `transformedGatewayResponse statusCode is null`.

  So always return a complete `transformedGatewayResponse` with both `body` and `statusCode`. The
  app's own 403/400 does not arrive as a status: it arrives inside the `result` as a tool error
  (`isError`), legible because the gateway runs with `exceptionLevel=DEBUG`.
