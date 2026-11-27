# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from types import SimpleNamespace

from app import runtime


def test_missing_user_message_returns_error():
    assert "error" in runtime.invoke({"accessToken": "t"})


def test_missing_access_token_returns_error():
    assert "error" in runtime.invoke({"userMessage": "hi", "turnId": "turn-1111"})


def test_missing_or_invalid_turn_id_returns_error():
    for turn_id in (None, "", "short", "has spaces", "x" * 129):
        payload = {"userMessage": "hi", "accessToken": "t"}
        if turn_id is not None:
            payload["turnId"] = turn_id
        assert runtime.invoke(payload) == {"error": "Missing or invalid 'turnId' in payload"}


def test_valid_payload_invokes_agent_and_ignores_a_payload_rep_subject_id(monkeypatch):
    """Anyone allowed to invoke the Runtime could put any rep in the payload, so the Runtime never
    reads a rep subject ID from it: run_agent derives the rep from the access token."""
    seen = {}

    def fake_run_agent(user_message, access_token, conversation_id=None, turn_id=None):
        seen.update(
            user_message=user_message,
            access_token=access_token,
            conversation_id=conversation_id,
            turn_id=turn_id,
        )
        return {"reply": "ok", "toolCalls": [], "conversationId": conversation_id}

    monkeypatch.setattr(runtime, "run_agent", fake_run_agent)
    out = runtime.invoke(
        {
            "userMessage": "hello",
            "accessToken": "JWT",
            "conversationId": "s9",
            "turnId": "turn-1111",
            "repSubjectId": "someone-else",
        }
    )
    assert out["reply"] == "ok"
    assert seen == {
        "user_message": "hello",
        "access_token": "JWT",
        "conversation_id": "s9",
        "turn_id": "turn-1111",
    }


def test_access_token_falls_back_to_request_context(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        runtime,
        "run_agent",
        lambda user_message, access_token, conversation_id=None, turn_id=None: (
            seen.update(access_token=access_token) or {"reply": "x"}
        ),
    )
    ctx = SimpleNamespace(request_headers={"Authorization": "Bearer CTX-TOKEN"})
    runtime.invoke({"userMessage": "hello", "turnId": "turn-1111"}, ctx)
    assert seen["access_token"] == "CTX-TOKEN"
