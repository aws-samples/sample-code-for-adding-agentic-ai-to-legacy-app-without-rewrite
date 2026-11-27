# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the Invoke API Lambda — the HTTP handler and the async worker.

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas -q
"""

import importlib.util
import io
import json
import os
import sys
import time

_HERE = os.path.dirname(__file__)
_RUNTIME_NAME = "orderdesk_runtime"
_RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-west-2:111:runtime/orderdesk_runtime-abc"
_load_count = 0


def _client_error(code: str, op: str = "Op"):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class _FakeDdb:
    """In-memory stand-in that speaks enough of the DynamoDB wire shape for this module: the turns
    table (keyed by turnId) and the answer-connections table (keyed by connectionId, queried by sub)."""

    def __init__(self):
        self.items: dict = {}
        self.connections: dict = {}
        self.gets: list = []
        self.failed_conditions = 0

    def put_item(  # noqa: N803 — boto3's casing
        self, TableName=None, Item=None, ConditionExpression=None, ExpressionAttributeValues=None
    ):
        turn_id = Item["turnId"]["S"]
        if ConditionExpression is not None and not _condition_holds(
            ConditionExpression, self.items.get(turn_id, {}), {}, ExpressionAttributeValues
        ):
            self.failed_conditions += 1
            raise _client_error("ConditionalCheckFailedException", "PutItem")
        self.items[turn_id] = dict(Item)

    def get_item(self, TableName=None, Key=None, ConsistentRead=None):  # noqa: N803
        self.gets.append({"turnId": Key["turnId"]["S"], "ConsistentRead": ConsistentRead})
        item = self.items.get(Key["turnId"]["S"])
        return {"Item": dict(item)} if item else {}

    def update_item(  # noqa: N803
        self,
        TableName=None,
        Key=None,
        UpdateExpression=None,
        ExpressionAttributeNames=None,
        ExpressionAttributeValues=None,
        ConditionExpression=None,
    ):
        names = ExpressionAttributeNames or {}
        turn_id = Key["turnId"]["S"]
        # DynamoDB evaluates a condition on a missing item against no attributes at all.
        if ConditionExpression is not None and not _condition_holds(
            ConditionExpression, self.items.get(turn_id, {}), names, ExpressionAttributeValues
        ):
            self.failed_conditions += 1
            raise _client_error("ConditionalCheckFailedException", "UpdateItem")
        item = self.items.setdefault(turn_id, {"turnId": Key["turnId"]})
        for assignment in UpdateExpression.replace("SET ", "").split(", "):
            name, placeholder = (p.strip() for p in assignment.split("="))
            item[names.get(name, name)] = ExpressionAttributeValues[placeholder]

    def query(  # noqa: N803
        self,
        TableName=None,
        IndexName=None,
        KeyConditionExpression=None,
        ExpressionAttributeNames=None,
        ExpressionAttributeValues=None,
    ):
        assert IndexName == "bySub"
        sub = ExpressionAttributeValues[":sub"]["S"]
        return {"Items": [dict(c) for c in self.connections.values() if c["sub"]["S"] == sub]}

    def delete_item(self, TableName=None, Key=None):  # noqa: N803
        self.connections.pop(Key["connectionId"]["S"], None)


def _condition_holds(expression: str, item: dict, names: dict, values: dict) -> bool:
    """Evaluate the small subset of DynamoDB condition syntax this module uses: clauses joined by AND
    or by OR (not both), each `attribute_not_exists(x)`, `x = :v`, `x > :v` or `x < :v`. Anything else
    fails the test loudly."""

    def typed(attr):
        ((kind, raw),) = attr.items()
        return int(raw) if kind == "N" else raw

    def clause_holds(clause: str) -> bool:
        if clause.startswith("attribute_not_exists(") and clause.endswith(")"):
            return names.get(clause[21:-1], clause[21:-1]) not in item
        for op in (" = ", " > ", " < "):
            if op in clause:
                left, right = (p.strip() for p in clause.split(op))
                attr = item.get(names.get(left, left))
                if attr is None:
                    return False
                a, b = typed(attr), typed(values[right])
                return {" = ": a == b, " > ": a > b, " < ": a < b}[op]
        raise AssertionError(f"condition clause this fake does not understand: {clause!r}")

    if " OR " in expression:
        return any(clause_holds(c.strip()) for c in expression.split(" OR "))
    return all(clause_holds(c.strip()) for c in expression.split(" AND "))


class _FakeLambda:
    def __init__(self, boom=False):
        self.calls: list = []
        self.boom = boom

    def invoke(self, **kwargs):
        if self.boom:
            raise RuntimeError("cannot reach lambda")
        self.calls.append(kwargs)
        return {"StatusCode": 202}


class _FakeAgentCore:
    def __init__(self, invoke_impl=None):
        self.calls: list = []
        self.invoke_impl = invoke_impl

    def invoke_agent_runtime(self, **kwargs):
        self.calls.append(kwargs)
        if self.invoke_impl:
            return self.invoke_impl(kwargs)
        body = json.dumps({"reply": "hi", "toolCalls": [{"tool": "t"}], "conversationId": "sess-1"})
        return {"response": io.BytesIO(body.encode())}


class _FakeControl:
    """ListAgentRuntimes. `runtimes` is what the account holds right now; tests change it."""

    def __init__(self):
        self.runtimes = [
            {"agentRuntimeName": _RUNTIME_NAME, "agentRuntimeArn": _RUNTIME_ARN, "status": "READY"}
        ]
        self.lists = 0

    def list_agent_runtimes(self, **_kwargs):
        self.lists += 1
        return {"agentRuntimes": list(self.runtimes)}


class _FakeSocketApi:
    def __init__(self):
        self.sent: list = []
        self.gone: set = set()

    def post_to_connection(self, ConnectionId=None, Data=None):  # noqa: N803
        if ConnectionId in self.gone:
            raise _client_error("GoneException", "PostToConnection")
        self.sent.append((ConnectionId, json.loads(Data)))


def _load(monkeypatch, invoke_impl=None, lambda_boom=False):
    """Import a fresh copy of the module with every boto3 client faked."""
    global _load_count
    _load_count += 1
    os.environ["AGENT_RUNTIME_NAME"] = _RUNTIME_NAME
    os.environ["TURNS_TABLE"] = "orderdesk-chat-turns"
    os.environ["WORKER_FUNCTION_NAME"] = "orderdesk-invoke-worker"
    os.environ["CONNECTIONS_TABLE"] = "orderdesk-answer-connections"
    os.environ["ANSWER_WEBSOCKET_MANAGEMENT_URL"] = (
        "https://abc.execute-api.us-west-2.amazonaws.com/live"
    )

    import boto3

    fakes = {
        "dynamodb": _FakeDdb(),
        "lambda": _FakeLambda(boom=lambda_boom),
        "bedrock-agentcore": _FakeAgentCore(invoke_impl),
        "bedrock-agentcore-control": _FakeControl(),
        "apigatewaymanagementapi": _FakeSocketApi(),
    }
    client_kwargs: dict = {}

    def _fake_client(service, *a, **k):
        client_kwargs[service] = k
        return fakes[service]

    monkeypatch.setattr(boto3, "client", _fake_client)

    asset_dir = os.path.join(_HERE, "..", "runtime", "invoke_api")
    monkeypatch.syspath_prepend(asset_dir)
    # These stable sibling-module names would otherwise retain the previous load's environment,
    # Runtime cache, and fake clients even though index.py itself gets a unique module name.
    sys.modules.pop("worker", None)
    sys.modules.pop("worker_support", None)

    path = os.path.join(asset_dir, "index.py")
    spec = importlib.util.spec_from_file_location(f"invoke_api_index_{_load_count}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ddb, mod.lam, mod.ac = fakes["dynamodb"], fakes["lambda"], fakes["bedrock-agentcore"]
    mod.ctl, mod.sock = fakes["bedrock-agentcore-control"], fakes["apigatewaymanagementapi"]
    mod._client_kwargs = client_kwargs
    return mod


# Cognito access-token claims for the two reps. `sub` is what the handler keys on: a fixed-length UUID.
MARY = {"sub": "68819350-6081-7004-a1b2-000000000001", "username": "mary_major@example.com"}
JOHN = {"sub": "68819350-6081-7004-a1b2-000000000002", "username": "john_stiles@example.com"}


def _post(user_message="hello", claims=None, auth="Bearer USER.TOKEN", body=None, key=None):
    if body is None:
        body = json.dumps({"userMessage": user_message, "conversationId": "sess-1"})
    headers = {"authorization": auth, "content-type": "application/json"}
    if key is not None:
        headers["idempotency-key"] = key
    return {
        "requestContext": {
            "http": {"method": "POST"},
            "authorizer": {"jwt": {"claims": claims or MARY}},
        },
        "headers": headers,
        "body": body,
    }


def _pending_turn(mod, turn_id="j1", deadline_in=60):
    """A turn row as `_submit` writes it, for tests that drive the worker directly."""
    now = int(time.time())
    mod.ddb.items[turn_id] = {
        "turnId": {"S": turn_id},
        "status": {"S": "pending"},
        "createdAt": {"N": str(now)},
        "deadlineAt": {"N": str(now + deadline_in)},
    }
    return turn_id


def _get(turn_id=None, claims=None, auth="Bearer USER.TOKEN"):
    event = {
        "requestContext": {
            "http": {"method": "GET"},
            "authorizer": {"jwt": {"claims": claims or MARY}},
        },
        "headers": {"authorization": auth},
    }
    if turn_id is not None:
        event["pathParameters"] = {"turnId": turn_id}
    return event


def _connect(mod, connection_id, claims=MARY, expires_in=3600):
    """An answer socket as answer_socket/ records it on $connect."""
    mod.ddb.connections[connection_id] = {
        "connectionId": {"S": connection_id},
        "sub": {"S": claims["sub"]},
        "expiresAt": {"N": str(int(time.time()) + expires_in)},
    }


# ---- submit (POST /chat) ------------------------------------------------------------------------


def test_submit_records_turn_and_hands_off_to_worker(monkeypatch):
    mod = _load(monkeypatch)
    resp = mod.handler(_post(claims={**MARY, "sub": "s-1"}), None)
    assert resp["statusCode"] == 202
    out = json.loads(resp["body"])
    assert out["status"] == "pending"
    turn_id = out["turnId"]

    # The turn row exists before the handoff, so a read can never beat it.
    item = mod.ddb.items[turn_id]
    assert item["status"]["S"] == "pending"
    assert (
        item["repSubjectId"]["S"] == "s-1"
    )  # verified claims, not the body -- and `sub`, not `username`
    assert int(item["expiresAt"]["N"]) > int(item["createdAt"]["N"])  # TTL set

    sent = json.loads(mod.lam.calls[0]["Payload"])["turn"]
    assert mod.lam.calls[0]["InvocationType"] == "Event"
    assert sent["userMessage"] == "hello"
    assert sent["accessToken"] == "USER.TOKEN"
    assert sent["repSubjectId"] == "s-1"


def test_rep_subject_id_is_sub_so_memory_never_sees_an_email(monkeypatch):
    """AgentCore Memory rejects an actorId containing `@` or `.`.

    The app maps the verified rep subject ID to that AWS actorId boundary. A pool built with alias
    attributes puts the email in the `username` claim, so keying on `username` would map
    `mary_major@example.com` to actorId -- a ValidationException on every recall, in a log nobody
    tails, while the turn still answers fine.
    """
    mod = _load(monkeypatch)
    resp = mod.handler(_post(claims=MARY), None)
    assert resp["statusCode"] == 202
    rep_subject_id = json.loads(mod.lam.calls[0]["Payload"])["turn"]["repSubjectId"]
    assert rep_subject_id == MARY["sub"]
    assert "@" not in rep_subject_id and "." not in rep_subject_id

    # CORS is owned by the HTTP API, not the Lambda: the handler must NOT emit access-control-*
    # headers (a second source would duplicate Access-Control-Allow-Origin and break the browser).
    assert not any(k.lower().startswith("access-control-") for k in resp["headers"])


def test_submit_never_stores_the_access_token(monkeypatch):
    """The exact end-user access token may ride the async relay but never the turns table."""
    mod = _load(monkeypatch)
    resp = mod.handler(_post(), None)
    item = mod.ddb.items[json.loads(resp["body"])["turnId"]]
    assert "USER.TOKEN" not in json.dumps(item)


def test_submit_rep_subject_id_ignores_client_body(monkeypatch):
    mod = _load(monkeypatch)
    body = json.dumps(
        {
            "userMessage": "x",
            "conversationId": "s",
            "repSubjectId": "attacker",
            "accessToken": "FAKE",
        }
    )
    mod.handler(_post(claims=MARY, body=body), None)
    sent = json.loads(mod.lam.calls[0]["Payload"])["turn"]
    assert sent["repSubjectId"] == MARY["sub"]
    assert sent["accessToken"] == "USER.TOKEN"


def test_an_access_token_without_sub_is_refused_not_keyed_on_username(monkeypatch):
    """The rep subject ID is `sub` only: a fixed-length UUID the caller can't choose. The namespace
    is built from it, and AWS's docs disagree on whether a recall's `namespace` is an exact or a
    prefix match, so a variable-length `username` fallback is refused rather than relied on."""
    mod = _load(monkeypatch)
    resp = mod.handler(_post(claims={"username": "mary"}), None)
    assert resp["statusCode"] == 401
    assert mod.lam.calls == []


def test_missing_access_token_is_401(monkeypatch):
    mod = _load(monkeypatch)
    assert mod.handler(_post(auth=""), None)["statusCode"] == 401


def test_missing_user_message_is_400(monkeypatch):
    mod = _load(monkeypatch)
    assert mod.handler(_post(body=json.dumps({"conversationId": "s"})), None)["statusCode"] == 400


def test_handoff_failure_marks_the_turn_failed(monkeypatch):
    """A turn we couldn't start must not be left pending."""
    mod = _load(monkeypatch, lambda_boom=True)
    resp = mod.handler(_post(), None)
    assert resp["statusCode"] == 502
    # Marked failed, so a late worker can't claim it: "try again" is true here, and only here.
    assert json.loads(resp["body"])["error"] == mod._NOT_STARTED
    assert [i["status"]["S"] for i in mod.ddb.items.values()] == ["failed"]


# ---- the browser's Idempotency-Key --------------------------------------------------------------


def test_a_resubmitted_send_finds_its_turn_and_starts_no_second_turn(monkeypatch):
    """The SPA resends a Send whose response it never saw, with the same key: same turn, one turn."""
    mod = _load(monkeypatch)
    first = mod.handler(_post(key="k-11111111"), None)
    again = mod.handler(_post(key="k-11111111"), None)

    assert first["statusCode"] == again["statusCode"] == 202
    assert json.loads(first["body"])["turnId"] == json.loads(again["body"])["turnId"]
    assert len(mod.lam.calls) == 1
    assert len(mod.ddb.items) == 1


def test_a_replay_reports_where_the_turn_is_now(monkeypatch):
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(key="k-22222222"), None)["body"])["turnId"]
    mod.worker(
        {"turn": {"turnId": turn_id, "conversationId": "sess-1", "userMessage": "hello"}}, None
    )

    replay = json.loads(mod.handler(_post(key="k-22222222"), None)["body"])
    assert replay["status"] == "done"
    assert replay["turnId"] == turn_id


def test_a_key_reused_for_a_different_request_is_refused(monkeypatch):
    mod = _load(monkeypatch)
    mod.handler(_post(user_message="refund order 1", key="k-33333333"), None)
    resp = mod.handler(_post(user_message="refund order 2", key="k-33333333"), None)
    assert resp["statusCode"] == 409
    assert len(mod.lam.calls) == 1


def test_the_same_key_from_two_reps_is_two_turns(monkeypatch):
    """The turn ID derives from the rep AND the key, so one rep can never land on another's turn."""
    mod = _load(monkeypatch)
    mary = json.loads(mod.handler(_post(key="k-44444444", claims=MARY), None)["body"])
    john = json.loads(mod.handler(_post(key="k-44444444", claims=JOHN), None)["body"])
    assert mary["turnId"] != john["turnId"]
    assert len(mod.lam.calls) == 2


def test_an_expired_turn_does_not_block_its_key(monkeypatch):
    """TTL deletion is lazy, so an expired row can still be in the table: it no longer counts."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(key="k-55555555"), None)["body"])["turnId"]
    mod.ddb.items[turn_id]["expiresAt"] = {"N": str(int(time.time()) - 1)}
    resp = mod.handler(_post(user_message="a new question", key="k-55555555"), None)
    assert resp["statusCode"] == 202
    assert len(mod.lam.calls) == 2


def test_a_malformed_key_is_400(monkeypatch):
    mod = _load(monkeypatch)
    assert mod.handler(_post(key="not a key!"), None)["statusCode"] == 400
    assert mod.lam.calls == []


def test_without_a_key_every_request_is_its_own_turn(monkeypatch):
    mod = _load(monkeypatch)
    mod.handler(_post(), None)
    mod.handler(_post(), None)
    assert len(mod.lam.calls) == 2


# ---- agent status (GET /chat) -------------------------------------------------------------------


def test_status_is_online_while_a_ready_runtime_has_the_name(monkeypatch):
    mod = _load(monkeypatch)
    out = mod.handler(_get(), None)
    assert out["statusCode"] == 200
    assert json.loads(out["body"]) == {"agent": "online"}


def test_status_is_offline_without_one_and_finds_a_new_one_at_once(monkeypatch):
    """Only a positive answer is cached, so a Runtime created live is found on the next request."""
    mod = _load(monkeypatch)
    mod.ctl.runtimes = [
        {"agentRuntimeName": _RUNTIME_NAME, "agentRuntimeArn": _RUNTIME_ARN, "status": "CREATING"},
        {"agentRuntimeName": "someone_else", "agentRuntimeArn": "arn:x", "status": "READY"},
    ]
    assert json.loads(mod.handler(_get(), None)["body"]) == {"agent": "offline"}

    mod.ctl.runtimes[0]["status"] = "READY"
    assert json.loads(mod.handler(_get(), None)["body"]) == {"agent": "online"}


def test_a_runtime_being_updated_still_counts_as_online(monkeypatch):
    """An update makes a new version of a Runtime that works: Assist must not go offline for it."""
    mod = _load(monkeypatch)
    mod.ctl.runtimes = [
        {"agentRuntimeName": _RUNTIME_NAME, "agentRuntimeArn": _RUNTIME_ARN, "status": "UPDATING"}
    ]
    assert json.loads(mod.handler(_get(), None)["body"]) == {"agent": "online"}


def test_a_found_runtime_is_cached_briefly(monkeypatch):
    mod = _load(monkeypatch)
    mod.handler(_get(), None)
    mod.handler(_get(), None)
    assert mod.ctl.lists == 1


# ---- turn read (GET /chat/{turnId}) ---------------------------------------------------------------


def test_turn_read_reports_pending_then_done(monkeypatch):
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]

    pending = json.loads(mod.handler(_get(turn_id), None)["body"])
    assert pending["status"] == "pending"
    # Reads must be strongly consistent: the worker's write and this read race by design.
    assert mod.ddb.gets[0]["ConsistentRead"] is True

    mod.worker(
        {"turn": {"turnId": turn_id, "conversationId": "sess-1", "userMessage": "hello"}}, None
    )

    done = json.loads(mod.handler(_get(turn_id), None)["body"])
    assert done["status"] == "done"
    assert done["reply"] == "hi"
    assert done["toolCalls"] == [{"tool": "t"}]
    assert done["conversationId"] == "sess-1"


def test_turn_read_reports_failure_with_a_message(monkeypatch):
    def _boom(_kwargs):
        raise RuntimeError("500 from runtime")

    mod = _load(monkeypatch, invoke_impl=_boom)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]
    mod.worker(
        {"turn": {"turnId": turn_id, "conversationId": "sess-1", "userMessage": "hello"}}, None
    )

    out = json.loads(mod.handler(_get(turn_id), None)["body"])
    assert out["status"] == "failed"
    # The turn had started, so it may have acted: the rep is told to check, not to retry.
    assert out["error"] == mod._OUTCOME_UNKNOWN


def test_turn_read_hides_another_reps_turn(monkeypatch):
    """404 rather than 403: a 403 would confirm the turn ID exists."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]
    resp = mod.handler(_get(turn_id, claims=JOHN), None)
    assert resp["statusCode"] == 404


def test_turn_read_unknown_turn_is_404(monkeypatch):
    mod = _load(monkeypatch)
    assert mod.handler(_get("nope"), None)["statusCode"] == 404


# ---- worker -------------------------------------------------------------------------------------


def test_worker_relays_access_token_and_turn_id_but_no_rep_subject_id(monkeypatch):
    """The Runtime derives the rep subject from the unchanged access-token relay; a repSubjectId in
    its payload would be one more value a caller could forge. The turn ID follows every Gateway call."""
    mod = _load(monkeypatch)
    _pending_turn(mod, "j1")
    mod.worker(
        {
            "turn": {
                "turnId": "j1",
                "repSubjectId": MARY["sub"],
                "conversationId": "sess-1",
                "userMessage": "hello",
                "accessToken": "USER.TOKEN",
            }
        },
        None,
    )
    call = mod.ac.calls[0]
    sent = json.loads(call["payload"])
    assert "repSubjectId" not in sent
    assert sent["accessToken"] == "USER.TOKEN"
    assert sent["turnId"] == "j1"
    # Found by name, not configured.
    assert call["agentRuntimeArn"] == _RUNTIME_ARN
    # runtimeSessionId must satisfy AgentCore's 33-256 char rule.
    assert 33 <= len(call["runtimeSessionId"]) <= 256


def test_worker_asks_for_the_turn_to_be_traced(monkeypatch):
    """Without an explicit header, botocore forwards this Lambda's own X-Ray header, which says
    Sampled=0, and the Runtime honours it: the agent exports no spans and nothing errors."""
    import re

    mod = _load(monkeypatch)
    for turn_id in ("j1", "j2"):
        _pending_turn(mod, turn_id)
        mod.worker({"turn": {"turnId": turn_id, "conversationId": "s", "userMessage": "x"}}, None)
    headers = [c["traceId"] for c in mod.ac.calls]
    pattern = r"Root=1-[0-9a-f]{8}-[0-9a-f]{24};Parent=[0-9a-f]{16};Sampled=1"
    assert all(re.fullmatch(pattern, h) for h in headers), headers
    assert headers[0] != headers[1], "one trace per turn"


def _runtime_session_id_for(monkeypatch, rep_subject_id, conversation_id):
    mod = _load(monkeypatch)
    _pending_turn(mod, "j1")
    turn = {
        "turnId": "j1",
        "repSubjectId": rep_subject_id,
        "conversationId": conversation_id,
        "userMessage": "x",
    }
    mod.worker({"turn": turn}, None)
    return mod.ac.calls[0]["runtimeSessionId"]


def test_one_reps_conversation_keeps_one_runtime_session(monkeypatch):
    # Turns of one conversation must land in the same Runtime session, or each pays a cold start.
    first = _runtime_session_id_for(monkeypatch, "rep-a", "conv-1")
    assert _runtime_session_id_for(monkeypatch, "rep-a", "conv-1") == first


def test_two_reps_sending_the_same_conversation_id_never_share_a_runtime_session(monkeypatch):
    # The conversation ID comes from the client body, so it cannot decide who shares a microVM.
    mary = _runtime_session_id_for(monkeypatch, "rep-a", "same-id")
    john = _runtime_session_id_for(monkeypatch, "rep-b", "same-id")
    assert mary != john
    # ...and the ID handed to AgentCore reveals neither input.
    assert "rep-a" not in mary and "same-id" not in mary


def test_worker_agent_structured_error_becomes_a_clean_reply(monkeypatch):
    def _err(_kwargs):
        return {"response": io.BytesIO(json.dumps({"error": "Missing access token"}).encode())}

    mod = _load(monkeypatch, invoke_impl=_err)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)
    item = mod.ddb.items["j1"]
    assert item["status"]["S"] == "done"
    assert "Sorry" in item["reply"]["S"]


def test_worker_keeps_the_turn_conversation_when_the_agent_omits_one(monkeypatch):
    def _no_conversation_id(_kwargs):
        return {"response": io.BytesIO(json.dumps({"reply": "ok", "toolCalls": []}).encode())}

    mod = _load(monkeypatch, invoke_impl=_no_conversation_id)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "sess-keep", "userMessage": "x"}}, None)
    assert mod.ddb.items["j1"]["conversationId"]["S"] == "sess-keep"


def test_worker_without_a_turn_id_does_nothing(monkeypatch):
    mod = _load(monkeypatch)
    mod.worker({}, None)
    assert mod.ac.calls == []
    assert mod.ddb.items == {}


def test_no_runtime_yet_is_a_clean_not_connected_failure(monkeypatch):
    """Before the Runtime exists the turn provably never starts, so "try again" is safe to say."""
    mod = _load(monkeypatch)
    mod.ctl.runtimes = []
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)
    assert mod.ac.calls == []
    assert mod.ddb.items["j1"]["status"]["S"] == "failed"
    assert mod.ddb.items["j1"]["error"]["S"] == mod._NOT_CONNECTED


def test_a_refused_invocation_never_started_so_the_rep_may_try_again(monkeypatch):
    """A throttle or a quota refusal is the service declining to run the turn: say "try again",
    and don't retry it from here."""
    for code in ("ThrottlingException", "ServiceQuotaExceededException"):

        def _refuse(_kwargs, code=code):
            raise _client_error(code, "InvokeAgentRuntime")

        mod = _load(monkeypatch, invoke_impl=_refuse)
        _pending_turn(mod, "j1")
        mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)
        assert len(mod.ac.calls) == 1, code
        assert mod.ddb.items["j1"]["status"]["S"] == "failed"
        assert mod.ddb.items["j1"]["error"]["S"] == mod._NOT_STARTED
        assert "try again" in mod._NOT_STARTED.lower()


def test_any_other_invocation_error_is_an_unknown_outcome(monkeypatch):
    """RuntimeClientError (and anything unlisted) can come from a turn that ran: never "try again"."""

    def _agent_failed(_kwargs):
        raise _client_error("RuntimeClientError", "InvokeAgentRuntime")

    mod = _load(monkeypatch, invoke_impl=_agent_failed)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)
    assert len(mod.ac.calls) == 1
    assert mod.ddb.items["j1"]["error"]["S"] == mod._OUTCOME_UNKNOWN


def test_a_runtime_gone_twice_is_not_connected_not_unknown(monkeypatch):
    """ResourceNotFound after a fresh lookup still means the turn never started."""

    def _gone(_kwargs):
        raise _client_error("ResourceNotFoundException", "InvokeAgentRuntime")

    mod = _load(monkeypatch, invoke_impl=_gone)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)
    assert len(mod.ac.calls) == 2
    assert mod.ddb.items["j1"]["error"]["S"] == mod._NOT_CONNECTED


def test_a_handoff_error_after_the_worker_claimed_the_turn_is_accepted(monkeypatch):
    """The invoke raised, but an earlier attempt was queued and claimed: the turn is running, so the
    rep must not be told to try again, and the turn must not be marked failed."""
    mod = _load(monkeypatch)

    def _queued_then_raised(**kwargs):
        turn_id = json.loads(kwargs["Payload"])["turn"]["turnId"]
        mod.ddb.items[turn_id]["claimedAt"] = {"N": str(int(time.time()))}
        raise RuntimeError("read timeout after the event was queued")

    monkeypatch.setattr(mod.lam, "invoke", _queued_then_raised)
    resp = mod.handler(_post(), None)
    body = json.loads(resp["body"])
    assert resp["statusCode"] == 202
    assert body["status"] == "pending"
    assert mod.ddb.items[body["turnId"]]["status"]["S"] == "pending"


def test_a_handoff_error_whose_failure_cannot_be_recorded_is_an_unknown_outcome(monkeypatch):
    """The invoke raised and the turn could not be marked failed: it is still pending, so a queued
    event may yet run it, and "try again" would invite a second turn."""
    mod = _load(monkeypatch, lambda_boom=True)

    def _ddb_update_down(**_kwargs):
        raise RuntimeError("dynamodb unavailable")

    monkeypatch.setattr(mod.ddb, "update_item", _ddb_update_down)
    resp = mod.handler(_post(), None)
    assert resp["statusCode"] == 502
    assert json.loads(resp["body"])["error"] == mod._OUTCOME_UNKNOWN


def test_a_runtime_replaced_since_it_was_found_is_looked_up_again(monkeypatch):
    """ResourceNotFound means the invocation never started, so the replacement is tried once."""
    new_arn = "arn:aws:bedrock-agentcore:us-west-2:111:runtime/orderdesk_runtime-new"

    def _impl(kwargs):
        if kwargs["agentRuntimeArn"] == _RUNTIME_ARN:
            raise _client_error("ResourceNotFoundException", "InvokeAgentRuntime")
        body = json.dumps({"reply": "from the new one", "toolCalls": []})
        return {"response": io.BytesIO(body.encode())}

    mod = _load(monkeypatch, invoke_impl=_impl)
    mod.handler(_get(), None)  # caches the old ARN
    mod.ctl.runtimes = [
        {"agentRuntimeName": _RUNTIME_NAME, "agentRuntimeArn": new_arn, "status": "READY"}
    ]
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)

    assert [c["agentRuntimeArn"] for c in mod.ac.calls] == [_RUNTIME_ARN, new_arn]
    assert mod.ddb.items["j1"]["reply"]["S"] == "from the new one"


# ---- the answer channel -------------------------------------------------------------------------


def test_a_finished_turn_is_pushed_to_every_socket_the_rep_has_open(monkeypatch):
    mod = _load(monkeypatch)
    _connect(mod, "mary-tab-1")
    _connect(mod, "mary-tab-2")
    _connect(mod, "john-tab", claims=JOHN)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "repSubjectId": MARY["sub"], "conversationId": "s"}}, None)

    assert sorted(cid for cid, _ in mod.sock.sent) == ["mary-tab-1", "mary-tab-2"]
    message = mod.sock.sent[0][1]
    assert message == {
        "type": "turn",
        "turnId": "j1",
        "status": "done",
        "reply": "hi",
        "toolCalls": [{"tool": "t"}],
        "conversationId": "sess-1",
    }
    # Written before it is pushed: a rep who missed the push reads the same answer.
    assert mod.ddb.items["j1"]["status"]["S"] == "done"
    assert mod._client_kwargs["apigatewaymanagementapi"]["endpoint_url"].endswith("/live")


def test_a_failed_turn_is_pushed_too(monkeypatch):
    def _boom(_kwargs):
        raise RuntimeError("read timeout")

    mod = _load(monkeypatch, invoke_impl=_boom)
    _connect(mod, "mary-tab")
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "repSubjectId": MARY["sub"], "conversationId": "s"}}, None)
    assert mod.sock.sent == [
        (
            "mary-tab",
            {"type": "turn", "turnId": "j1", "status": "failed", "error": mod._OUTCOME_UNKNOWN},
        )
    ]


def test_a_gone_socket_is_forgotten_and_an_expired_one_skipped(monkeypatch):
    mod = _load(monkeypatch)
    _connect(mod, "closed-tab")
    _connect(mod, "stale-token-tab", expires_in=-10)
    _connect(mod, "live-tab")
    mod.sock.gone = {"closed-tab"}
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "repSubjectId": MARY["sub"], "conversationId": "s"}}, None)

    assert [cid for cid, _ in mod.sock.sent] == ["live-tab"]
    assert "closed-tab" not in mod.ddb.connections


def test_a_turn_too_big_for_one_message_is_announced_and_read(monkeypatch):
    def _big(_kwargs):
        body = json.dumps({"reply": "x" * 200_000, "toolCalls": []})
        return {"response": io.BytesIO(body.encode())}

    mod = _load(monkeypatch, invoke_impl=_big)
    _connect(mod, "mary-tab")
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "repSubjectId": MARY["sub"], "conversationId": "s"}}, None)
    assert mod.sock.sent == [
        ("mary-tab", {"type": "turn", "turnId": "j1", "status": "done", "fetch": True})
    ]


# ---- bounding a turn ----------------------------------------------------------------------------


def test_agent_client_has_retries_off_and_an_explicit_read_timeout(monkeypatch):
    """Load-bearing, not tuning: boto3 defaults here are read_timeout=60 s with `legacy` retries. A
    turn past 60 s would be RETRIED — a second agent turn, which may not decide what the first did."""
    mod = _load(monkeypatch)
    _pending_turn(mod, "j1")
    mod.worker({"turn": {"turnId": "j1", "conversationId": "s", "userMessage": "x"}}, None)

    cfg = mod._client_kwargs["bedrock-agentcore"]["config"]
    # Check what botocore EFFECTIVELY does, not what the dict says: a client Config's `max_attempts`
    # counts retries (botocore normalizes it to total = value + 1), so `max_attempts: 1` would pass a
    # naive dict check and still retry once.
    import botocore.session

    real = botocore.session.get_session().create_client(
        "bedrock-agentcore",
        region_name="us-west-2",
        aws_access_key_id="x",
        # Fake credentials keep botocore offline; this client is only inspected, never invoked.
        aws_secret_access_key="x",  # noqa: S106  # nosec B106
        config=cfg,
    )
    assert real.meta.config.retries["total_max_attempts"] == 1  # the initial attempt, no retry
    assert cfg.read_timeout == mod._AGENT_READ_TIMEOUT_SECONDS
    # The worker must give up before the deadline the handler recorded, so a slow turn produces a
    # written failure with a real message rather than the deadline's generic one.
    assert mod._AGENT_READ_TIMEOUT_SECONDS < mod._TURN_DEADLINE_SECONDS


def test_the_handoff_client_gives_up_inside_the_function_timeout(monkeypatch):
    """boto3's defaults (60 s timeouts, `legacy` retries) outlast the Invoke API's 15 s timeout: a stalled
    handoff would kill the function before `_fail_unclaimed` runs, and the rep would get a bare 500."""
    mod = _load(monkeypatch)
    assert mod.handler(_post(), None)["statusCode"] == 202

    cfg = mod._client_kwargs["lambda"]["config"]
    import botocore.session

    real = botocore.session.get_session().create_client(
        "lambda",
        region_name="us-west-2",
        aws_access_key_id="x",
        # Fake credentials keep botocore offline; this client is only inspected, never invoked.
        aws_secret_access_key="x",  # noqa: S106  # nosec B106
        config=cfg,
    )
    attempts = real.meta.config.retries["total_max_attempts"]
    # Standard-mode backoff before the first retry is random() * 1 s.
    worst = attempts * (cfg.connect_timeout + cfg.read_timeout) + (attempts - 1) * 1
    # Read the Invoke API's timeout from the stack, so lowering it there fails this test.
    import re

    with open(os.path.join(_HERE, "..", "..", "lib", "agentcore-stack.ts"), encoding="utf-8") as f:
        stack = f.read()
    found = re.search(r"'InvokeApiFn',.*?timeout: cdk\.Duration\.seconds\((\d+)\)", stack, re.S)
    assert found, "InvokeApiFn's timeout not found in agentcore-stack.ts"
    assert worst <= int(found.group(1)) - 3  # room left for the turn's two DynamoDB writes


def test_submit_records_a_deadline(monkeypatch):
    mod = _load(monkeypatch)
    resp = mod.handler(_post(), None)
    item = mod.ddb.items[json.loads(resp["body"])["turnId"]]
    created = int(item["createdAt"]["N"])
    assert int(item["deadlineAt"]["N"]) == created + mod._TURN_DEADLINE_SECONDS
    # The deadline bounds the turn; the TTL only reaps the row afterwards. They are not the same thing.
    assert int(item["expiresAt"]["N"]) > int(item["deadlineAt"]["N"])


def test_a_pending_turn_past_its_deadline_is_reported_as_failed(monkeypatch):
    """The one failure the worker cannot report itself: dying without writing, or a dropped async
    invoke. Without this the row stays `pending` forever."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]
    # Backdate the deadline rather than sleeping.
    mod.ddb.items[turn_id]["deadlineAt"] = {"N": str(int(time.time()) - 1)}

    out = json.loads(mod.handler(_get(turn_id), None)["body"])
    assert out["status"] == "failed"
    # The API stopped waiting; the turn may not have stopped. Never an invitation to retry.
    assert out["error"] == mod._OUTCOME_UNKNOWN
    # Reported, not written: a read path must not mutate, and the worker may still finish.
    assert mod.ddb.items[turn_id]["status"]["S"] == "pending"


def test_a_late_worker_result_still_wins_after_a_reported_timeout(monkeypatch):
    """A worker that claimed the turn in time but finishes after the deadline. A read has already
    reported the turn as unfinished; because that was reported rather than written, the late result
    still lands and leaves the row correct."""
    seen = {}

    def _slow(_kwargs):
        mod, turn_id = seen["mod"], seen["turn"]
        mod.ddb.items[turn_id]["deadlineAt"] = {"N": str(int(time.time()) - 1)}
        seen["during"] = json.loads(mod.handler(_get(turn_id), None)["body"])
        body = json.dumps({"reply": "hi", "toolCalls": [], "conversationId": "sess-1"})
        return {"response": io.BytesIO(body.encode())}

    mod = _load(monkeypatch, invoke_impl=_slow)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]
    seen.update(mod=mod, turn=turn_id)
    mod.worker(
        {"turn": {"turnId": turn_id, "conversationId": "sess-1", "userMessage": "hello"}}, None
    )

    assert seen["during"]["status"] == "failed"
    out = json.loads(mod.handler(_get(turn_id), None)["body"])
    assert out["status"] == "done"
    assert out["reply"] == "hi"


# ---- running each turn at most once --------------------------------------------------------------


def _turn_event(turn_id):
    return {"turn": {"turnId": turn_id, "conversationId": "sess-1", "userMessage": "refund it"}}


def test_a_duplicate_delivery_of_the_same_turn_runs_no_second_turn(monkeypatch):
    """Lambda can deliver one async event twice even when nothing failed, and retryAttempts: 0 does
    not cover that. The worker claims the turn first and a duplicate finds the claim taken."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]

    mod.worker(_turn_event(turn_id), None)
    mod.worker(_turn_event(turn_id), None)

    assert len(mod.ac.calls) == 1
    assert mod.ddb.failed_conditions == 1
    assert mod.ddb.items[turn_id]["status"]["S"] == "done"


def test_a_turn_past_its_deadline_is_never_started(monkeypatch):
    """Past the deadline the rep has been told the turn did not finish, and may have asked again."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]
    mod.ddb.items[turn_id]["deadlineAt"] = {"N": str(int(time.time()) - 1)}

    mod.worker(_turn_event(turn_id), None)

    assert mod.ac.calls == []
    assert json.loads(mod.handler(_get(turn_id), None)["body"])["error"] == mod._OUTCOME_UNKNOWN


def test_a_turn_whose_handoff_was_marked_failed_is_never_started(monkeypatch):
    """The rep was told "please try again" when the handoff failed; a worker that starts anyway must
    not act on the request they are about to re-send."""
    mod = _load(monkeypatch)
    turn_id = _pending_turn(mod, "j1")
    mod.ddb.items[turn_id]["status"] = {"S": "failed"}

    mod.worker(_turn_event(turn_id), None)

    assert mod.ac.calls == []


def test_a_claim_that_cannot_be_written_runs_nothing(monkeypatch):
    """If the claim write itself errors, the worker cannot prove this is the first delivery."""
    mod = _load(monkeypatch)
    turn_id = _pending_turn(mod, "j1")

    def _ddb_down(**_kwargs):
        raise RuntimeError("dynamodb unavailable")

    monkeypatch.setattr(mod.ddb, "update_item", _ddb_down)
    mod.worker(_turn_event(turn_id), None)

    assert mod.ac.calls == []


def test_only_a_request_that_never_started_is_told_to_try_again(monkeypatch):
    """Split on one question: could a turn have started?"""
    mod = _load(monkeypatch, lambda_boom=True)
    resp = mod.handler(_post(), None)
    assert json.loads(resp["body"])["error"] == mod._NOT_STARTED

    assert "try again" not in mod._OUTCOME_UNKNOWN.lower()
    assert "check the order" in mod._OUTCOME_UNKNOWN.lower()


def test_a_read_that_cannot_reach_the_turn_does_not_invite_a_retry(monkeypatch):
    """A failed read says nothing about the turn, which may be running right now."""
    mod = _load(monkeypatch)
    turn_id = json.loads(mod.handler(_post(), None)["body"])["turnId"]

    def _read_fails(**_kwargs):
        raise RuntimeError("throttled")

    monkeypatch.setattr(mod.ddb, "get_item", _read_fails)
    resp = mod.handler(_get(turn_id), None)

    assert resp["statusCode"] == 502
    assert json.loads(resp["body"])["error"] == mod._OUTCOME_UNKNOWN
