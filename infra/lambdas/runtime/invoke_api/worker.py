# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Async worker for one accepted Assist turn."""

import json
import logging

import worker_support as support

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def worker(event, _context):
    """Claim, run, persist, and push one agent turn."""
    turn = (event or {}).get("turn") or {}
    turn_id = turn.get("turnId")
    if not turn_id:
        logger.error("worker invoked without a turn id; nothing to do")
        return

    # Exactly one delivery may cross this conditional DynamoDB write.
    if not support.claim_turn_once(turn_id):
        return

    rep_subject_id = turn.get("repSubjectId") or ""
    conversation_id = turn.get("conversationId") or ""
    runtime_session_id = support.runtime_session_id_for(rep_subject_id, conversation_id)

    # The browser sent this exact Cognito access token in Authorization. API Gateway validated it,
    # and the handler relayed the unchanged end-user access token to this async worker as accessToken.
    # The Runtime invocation is authorized separately with the worker's IAM identity; that IAM auth
    # neither replaces nor transforms the end-user token. The agent relays the same access token
    # unchanged in Authorization to AgentCore Gateway. The turn ID follows tool calls as turnId.
    runtime_request = {
        "userMessage": turn.get("userMessage"),
        "accessToken": turn.get("accessToken"),
        "conversationId": conversation_id,
        "turnId": turn_id,
    }

    result, failure = _invoke(runtime_session_id, runtime_request)
    if failure:
        support.persist_turn_failure(turn_id, failure)
        support.push_to_answer_sockets(
            rep_subject_id, support.turn_failure_message(turn_id, failure)
        )
        return

    reply, tool_calls, result_conversation_id = _normalize_result(result, conversation_id)
    support.persist_turn_result(turn_id, reply, tool_calls, result_conversation_id)
    # Best effort: stale sockets are removed; oversized answers become fetch pointers.
    support.push_to_answer_sockets(
        rep_subject_id,
        support.turn_result_message(turn_id, reply, tool_calls, result_conversation_id),
    )


def _invoke(runtime_session_id: str, request: dict) -> tuple[object, str | None]:
    try:
        return support.invoke_agent_turn(runtime_session_id, json.dumps(request).encode()), None
    except support.NotConnected:
        return None, support._NOT_CONNECTED
    except support.NotStarted:
        return None, support._NOT_STARTED
    except Exception as exc:  # noqa: BLE001 — a started turn's outcome may be unknown
        logger.exception("agent invocation failed: %s", type(exc).__name__)
        return None, support._OUTCOME_UNKNOWN


def _normalize_result(result: object, conversation_id: str) -> tuple[str, list, str]:
    if not isinstance(result, dict):
        return "", [], conversation_id
    if result.get("error"):
        return f"Sorry — {result['error']}", [], conversation_id
    return (
        result.get("reply", ""),
        result.get("toolCalls", []),
        result.get("conversationId") or conversation_id,
    )
