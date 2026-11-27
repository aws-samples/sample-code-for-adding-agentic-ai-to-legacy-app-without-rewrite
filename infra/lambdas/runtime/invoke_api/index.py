# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Invoke API — the one authenticated door the assist SPA talks to.

This is the assist's own backend, so the browser never calls the agent
Runtime directly. Three routes behind the Cognito JWT authorizer, and an async worker:

  - ``POST /chat``           accept a turn: record a turn, hand it to the worker, return 202 + turnId
  - ``GET  /chat``           is the agent online? (a Runtime named ``AGENT_RUNTIME_NAME`` is serving)
  - ``GET  /chat/{turnId}``   the turn: the catch-up read for a client that missed the push
  - ``worker`` (async)       claim the turn, run the turn against the Runtime, write the result, and
                             push it down the rep's open answer sockets (``answer_socket/``)

Why a turn and a push rather than one request
--------------------------------------------
An agent turn's length is the model's decision, one tool call at a time: a few seconds for a lookup,
longer for a turn that chains tools. API Gateway caps an HTTP API integration at **30 s**, and the cap
is not raisable. A turn that outlived a synchronous request would fail the rep's request while the
turn carried on behind it, refund included, and the rep's natural reaction to an error is to ask
again. So the request only *accepts* the turn, and the answer comes back on a WebSocket the SPA
already holds open. **Don't hold a request open for work whose length you don't control.**

That raises the ceiling; it does not remove it. The worker still waits on the Runtime for up to
``_AGENT_READ_TIMEOUT_SECONDS``, and the turn gives up at ``_TURN_DEADLINE_SECONDS``. Nothing here
cancels a turn that outlives that wait, so every failure a started turn can produce says the outcome
is unknown and to check the order.

Idempotency, from the Send button down
--------------------------------------
The SPA mints an ``Idempotency-Key`` per Send and sends it as a header, beside the user message, never
in it. The turn ID is derived from the rep subject ID and that key, and the turn row is written only
if it does not exist, so a resubmitted Send whose first response was lost finds its own turn and
starts no second turn. A key reused for a *different* submission is refused with 409.

The turn ID then travels on as the **turn ID**: in the Runtime payload, and from the agent on every
Gateway call it makes in that turn, as a header. The Gateway interceptor derives the refund's own
``Idempotency-Key`` from the rep subject ID, the turn ID and what the refund is (order, amount,
currency), so the same refund repeated inside one turn -- or by a re-run of the same turn -- is one
refund to the legacy application's ``UNIQUE(order_id, idempotency_key)``.

**Retries stay off anyway** (``retryAttempts: 0`` in ``AgentCoreStack``, ``total_max_attempts: 1``
in ``worker_support.py``, and ``claim_turn_once`` against a duplicate delivery). A re-run turn is a
second model run, and a model asked twice need not make the same call twice: the derived key makes a
*repeated* refund safe, not a *different* one.

Two properties worth not breaking
---------------------------------
**The end-user access token is never stored.** The exact Cognito access token is relayed unchanged to
the agent, then unchanged in ``Authorization`` to the Gateway. The worker needs it, but it travels in
the async invocation payload only. The turns table holds the rep subject ID, status, reply and the
turn's tool trace (tool inputs *and results*), never a credential. Rows expire after an hour by TTL,
and DynamoDB deletes expired items lazily, so treat the table as a short-lived second copy of what
the model saw, not as nothing.

**The Runtime is found by name**, not configured: ``ListAgentRuntimes`` for a runtime called
``AGENT_RUNTIME_NAME`` that is READY or UPDATING, cached for a minute per warm environment. That is
what makes Assist come online by itself when the Runtime is created, and go offline at its next check
once it is deleted. The worker's invoke permission is scoped to that name. In production you would pin
the ARN in configuration instead; here, discovery is the point.
"""

import hashlib
import json
import logging
import os
import re
import time
import uuid

from worker import worker as worker
from worker_support import _AGENT_READ_TIMEOUT_SECONDS as _AGENT_READ_TIMEOUT_SECONDS
from worker_support import _NOT_CONNECTED as _NOT_CONNECTED
from worker_support import _NOT_STARTED as _NOT_STARTED
from worker_support import _OUTCOME_UNKNOWN as _OUTCOME_UNKNOWN
from worker_support import _TURN_DEADLINE_SECONDS as _TURN_DEADLINE_SECONDS
from worker_support import _TURNS_TABLE as _TURNS_TABLE
from worker_support import client as _client
from worker_support import error_code as _error_code
from worker_support import runtime_arn as _runtime_arn

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# This value belongs only to the HTTP handoff. Shared values live in worker_support.py because one
# code asset backs two functions with different environments.
_WORKER_FUNCTION_NAME = os.environ.get("WORKER_FUNCTION_NAME", "")

# A turn record is a handoff between two Lambdas, not a system of record. Keep it only long enough for
# the SPA to read the result, then let DynamoDB's TTL remove it. It is also the idempotency window.
_TURN_TTL_SECONDS = 3600

# The worker's read timeout and this deadline live together in worker_support.py so their ordering is
# explicit. The deadline is imported above because the HTTP handler records and evaluates it.

# An Idempotency-Key the SPA minted (crypto.randomUUID) or anything of that shape.
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

# CORS is owned entirely by the HTTP API (corsPreflight in AgentCoreStack): the gateway answers the
# unauthenticated OPTIONS preflight itself and ignores CORS headers from the integration, so this Lambda
# emits none -- a single CORS source avoids a duplicate Access-Control-Allow-Origin in the browser.
_CONVERSATION_RE = re.compile(r"[^a-zA-Z0-9_-]")


def _turn_id(rep_subject_id: str, submission_idempotency_key: str) -> str:
    """The turn for one rep's Send: the same key from the same rep is always the same turn."""
    seed = f"{rep_subject_id}\n{submission_idempotency_key}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


def _resp(status: int, body: dict) -> dict:
    # no-store: every answer here is one rep's, as of now -- the agent's status, a turn's state.
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body),
    }


def _claims(event: dict) -> dict:
    try:
        return event["requestContext"]["authorizer"]["jwt"]["claims"] or {}
    except (KeyError, TypeError):
        return {}


def _header(event: dict, name: str) -> str | None:
    for key, value in (event.get("headers") or {}).items():
        if isinstance(key, str) and key.lower() == name:
            return value
    return None


def _access_token(event: dict) -> str | None:
    authorization = _header(event, "authorization") or ""
    return authorization[7:] if authorization.lower().startswith("bearer ") else None


def _method(event: dict) -> str:
    try:
        return (event["requestContext"]["http"]["method"] or "").upper()
    except (KeyError, TypeError):
        return ""


# ---- HTTP entry point ---------------------------------------------------------------------------


def handler(event, _context):
    # OPTIONS preflight never reaches this Lambda: the HTTP API answers it from its CORS config.
    claims = _claims(event)
    # Rep identity from the VERIFIED token, not the request body (prevents memory/scope spoofing).
    #
    # `sub` ONLY, deliberately, for two reasons. (1) The long-term namespace is built from it,
    # `support/{actorId}/`, where actorId is AgentCore Memory's required placeholder, so the rep
    # subject ID mapped to it must be something the caller cannot choose and every rep's must be the
    # same shape. AWS's own docs disagree on whether RetrieveMemoryRecords' `namespace` is an exact or
    # a prefix match (botocore says prefix; the SDK and a live probe say exact, with `namespacePath` as
    # the hierarchical form), so this depends on neither: a trailing slash (AWS's documented guard)
    # and `sub`, a fixed-length UUID, so no rep's id is a prefix of another's. (2) AgentCore Memory's
    # actorId boundary rejects `@` or `.`, so an email fails every recall silently. `username` looks
    # safe only in this pool (email sign-in makes it a generated id), so it is not a fallback.
    rep_subject_id = claims.get("sub")
    access_token = _access_token(event)
    if not rep_subject_id or not access_token:
        return _resp(401, {"error": "unauthorized"})

    if _method(event) == "GET":
        turn_id = (event.get("pathParameters") or {}).get("turnId")
        if turn_id:
            return _turn_status(turn_id, rep_subject_id)
        return _status()
    return _submit(event, rep_subject_id, access_token)


def _status() -> dict:
    try:
        online = _runtime_arn() is not None
    except Exception as exc:  # noqa: BLE001 — say "unknown" rather than guess
        logger.exception("could not look up the runtime: %s", type(exc).__name__)
        return _resp(502, {"error": "Could not reach the agent."})
    return _resp(200, {"agent": "online" if online else "offline"})


def _submit(event: dict, rep_subject_id: str, access_token: str) -> dict:
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"error": "invalid JSON body"})
    user_message = body.get("userMessage")
    if not user_message or not isinstance(user_message, str):
        return _resp(400, {"error": "missing 'userMessage'"})
    submission_idempotency_key = _header(event, "idempotency-key")
    if submission_idempotency_key is not None and not _KEY_RE.match(submission_idempotency_key):
        return _resp(400, {"error": "invalid Idempotency-Key"})

    raw_conversation_field = str(body.get("conversationId") or "")
    # Conversation ID: reuse the client's sanitised value or mint one; return it for the SPA to keep.
    conversation_id = _CONVERSATION_RE.sub("", raw_conversation_field) or uuid.uuid4().hex
    # No key, no dedupe: a caller that sends none gets a fresh turn per request.
    turn_id = (
        _turn_id(rep_subject_id, submission_idempotency_key)
        if submission_idempotency_key
        else uuid.uuid4().hex
    )
    # Replay identity is exactly SHA-256(user message + newline + raw submitted conversation field).
    # It deliberately fingerprints neither the whole HTTP request nor the sanitised/generated ID.
    submission_fingerprint = hashlib.sha256(
        f"{user_message}\n{raw_conversation_field}".encode()
    ).hexdigest()
    now = int(time.time())

    # Record the turn BEFORE handing it off, so a read can never arrive before the row exists. The
    # condition is the dedupe: a live row for this turn ID means this Send was already accepted.
    try:
        _client("dynamodb").put_item(
            TableName=_TURNS_TABLE,
            Item={
                "turnId": {"S": turn_id},
                # The owner, checked on every read: a turn's reply is readable only by the rep who
                # asked for it.
                "repSubjectId": {"S": rep_subject_id},
                "conversationId": {"S": conversation_id},
                "submissionFingerprint": {"S": submission_fingerprint},
                "status": {"S": "pending"},
                "createdAt": {"N": str(now)},
                # When a read should stop believing this turn is still coming (see
                # _TURN_DEADLINE_SECONDS). Recorded on the turn so every client gets the same answer.
                "deadlineAt": {"N": str(now + _TURN_DEADLINE_SECONDS)},
                "expiresAt": {"N": str(now + _TURN_TTL_SECONDS)},
            },
            # TTL deletion is lazy, so an expired row can still be there: it no longer counts.
            ConditionExpression="attribute_not_exists(turnId) OR expiresAt < :now",
            ExpressionAttributeValues={":now": {"N": str(now)}},
        )
    except Exception as exc:  # noqa: BLE001 — surface a clean error, never leak internals
        if _error_code(exc) == "ConditionalCheckFailedException":
            return _replay(turn_id, rep_subject_id, submission_fingerprint)
        logger.exception("could not record turn: %s", type(exc).__name__)
        return _resp(502, {"error": _NOT_STARTED})

    # The exact end-user access token is in this payload and NOT in the table (see module docstring).
    try:
        _client("lambda").invoke(
            FunctionName=_WORKER_FUNCTION_NAME,
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "turn": {
                        "turnId": turn_id,
                        "repSubjectId": rep_subject_id,
                        "conversationId": conversation_id,
                        "userMessage": user_message,
                        "accessToken": access_token,
                    }
                }
            ).encode(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("could not start turn: %s", type(exc).__name__)
        # The SDK retries the invoke, so an attempt that failed here may still have queued the event,
        # and a worker may already have claimed it. Only an unclaimed turn is marked failed: that also
        # stops a worker that starts later (its claim requires the turn to be pending, see
        # claim_turn_once in worker_support.py), and only then is "try again" true. A claimed turn is a
        # running turn, so it is accepted.
        marked = _fail_unclaimed_turn(turn_id, _NOT_STARTED)
        if marked is True:
            return _resp(502, {"error": _NOT_STARTED})
        if marked is None:
            # Neither failed nor known to be claimed: a queued event may still run the turn.
            return _resp(502, {"error": _OUTCOME_UNKNOWN})
        logger.warning("turn %s was claimed despite the handoff error; accepting it", turn_id)

    return _resp(202, {"turnId": turn_id, "conversationId": conversation_id, "status": "pending"})


def _replay(turn_id: str, rep_subject_id: str, submission_fingerprint: str) -> dict:
    """A Send that was already accepted: answer with its turn, and start nothing."""
    try:
        item = (
            _client("dynamodb")
            .get_item(TableName=_TURNS_TABLE, Key={"turnId": {"S": turn_id}}, ConsistentRead=True)
            .get("Item")
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("could not read turn: %s", type(exc).__name__)
        return _resp(502, {"error": _OUTCOME_UNKNOWN})
    if not item or item.get("repSubjectId", {}).get("S") != rep_subject_id:
        return _resp(409, {"error": "This Idempotency-Key cannot be reused."})
    if item.get("submissionFingerprint", {}).get("S") != submission_fingerprint:
        return _resp(
            409, {"error": "This Idempotency-Key was already used for a different request."}
        )
    return _resp(
        202,
        {
            "turnId": turn_id,
            "conversationId": item.get("conversationId", {}).get("S", ""),
            "status": item.get("status", {}).get("S", "pending"),
        },
    )


def _turn_status(turn_id: str, rep_subject_id: str) -> dict:
    try:
        got = _client("dynamodb").get_item(
            TableName=_TURNS_TABLE,
            Key={"turnId": {"S": turn_id}},
            # The worker's write and this read race by design. An eventually-consistent read can
            # miss a result that already landed.
            ConsistentRead=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("could not read turn: %s", type(exc).__name__)
        # A failed READ says nothing about the turn, which may be running right now.
        return _resp(502, {"error": _OUTCOME_UNKNOWN})

    item = got.get("Item")
    # Someone else's turn is reported as missing rather than forbidden: a 403 would confirm that this
    # turn ID exists, which is information the caller is not entitled to.
    if not item or item.get("repSubjectId", {}).get("S") != rep_subject_id:
        return _resp(404, {"error": "unknown turn"})

    status = item.get("status", {}).get("S", "pending")
    out = {
        "status": status,
        "turnId": turn_id,
        "conversationId": item.get("conversationId", {}).get("S", ""),
        "reply": item.get("reply", {}).get("S", ""),
        "toolCalls": json.loads(item.get("toolCalls", {}).get("S", "[]")),
    }

    # A turn still pending past its deadline is over, whatever the row says. This is the one failure the
    # worker cannot report on its own — it dying without writing, or its async invocation being dropped.
    # Deliberately REPORTED, not written: a read path shouldn't mutate, and the worker may yet finish.
    deadline = int(item.get("deadlineAt", {}).get("N") or 0)
    if status == "pending" and deadline and time.time() > deadline:
        out["status"] = "failed"
        out["error"] = _OUTCOME_UNKNOWN
        return _resp(200, out)

    if status == "failed":
        out["error"] = item.get("error", {}).get("S", "The assistant could not complete the turn.")
    return _resp(200, out)


# ``worker`` is imported above so the deployed handler remains ``index.worker``.


def _fail_unclaimed_turn(turn_id: str, message: str) -> bool | None:
    """Mark the turn failed unless a worker has claimed it.

    True: marked failed, so no worker will run it and "try again" is true. False: a worker has claimed
    it, so the turn is on. None: the write itself failed, so the turn is still pending and a queued event
    may still run it; the caller must not say "try again".
    """
    try:
        _client("dynamodb").update_item(
            TableName=_TURNS_TABLE,
            Key={"turnId": {"S": turn_id}},
            UpdateExpression="SET #s = :s, #e = :m",
            ConditionExpression="attribute_not_exists(claimedAt)",
            ExpressionAttributeNames={"#s": "status", "#e": "error"},
            ExpressionAttributeValues={":s": {"S": "failed"}, ":m": {"S": message}},
        )
    except Exception as exc:  # noqa: BLE001
        if _error_code(exc) == "ConditionalCheckFailedException":
            return False
        logger.exception("could not mark turn failed: %s", type(exc).__name__)
        return None
    return True
