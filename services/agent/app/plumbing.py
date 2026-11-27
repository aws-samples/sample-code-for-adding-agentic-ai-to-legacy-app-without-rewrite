# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Supporting code: what ``agent.py`` and ``memory.py`` call, kept out of them.

That way those two files read as the integration itself: the MCP client that relays the rep's exact
access token unchanged, the recall/record calls, and the order they happen in.
"""

import base64
import json
from typing import Any


def rep_subject_from_access_token(access_token: str) -> str | None:
    """Map the already-validated access token's Cognito ``sub`` to the rep subject ID.

    Safe only because of where ``run_agent`` calls it: after the Gateway has accepted this exact
    relayed access token on ``tools/list`` (its JWT authorizer checks signature, issuer, client and
    expiry). Memory is keyed on the verified rep subject ID, never on an identity the Runtime caller
    supplies.
    """
    try:
        part = access_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return None
    sub = claims.get("sub") if isinstance(claims, dict) else None
    return sub if isinstance(sub, str) and sub else None


_MAX_TOOL_PAGES = 50


def list_all_tools(client: Any) -> list:
    """Every tool the Gateway lists, following the MCP pagination cursor.

    Strands' ``list_tools_sync()`` returns ONE page. A Gateway with enough tools paginates, and a
    single call would drop the rest without a word: the model would simply never see them. The first
    call is the bare one (the Gateway's JWT check happens on it); later pages pass the cursor.
    """
    page = client.list_tools_sync()
    tools = list(page)
    token = getattr(page, "pagination_token", None)
    for _ in range(_MAX_TOOL_PAGES):
        if not token:
            break
        page = client.list_tools_sync(pagination_token=token)
        tools.extend(page)
        token = getattr(page, "pagination_token", None)
    return tools


def default_memory(config: Any):
    """The Memory for this turn, or ``None`` when no ``MEMORY_ID`` is configured."""
    if not config.memory_id:
        return None
    from .memory import Memory

    return Memory(config.memory_id, config.region)


def reply_text(result: Any) -> str:
    """Best-effort extraction of the assistant's final text from a Strands AgentResult."""
    message = getattr(result, "message", None)
    if isinstance(message, dict):
        parts = [b.get("text", "") for b in message.get("content", []) if isinstance(b, dict)]
        text = "".join(parts).strip()
        if text:
            return text
    return str(result)


def extract_tool_calls(messages: list[dict]) -> list[dict]:
    """Flatten Strands messages into a UI-friendly tool-call trace (tool, input, result)."""
    results_by_id: dict[str, Any] = {}
    for msg in messages:
        for block in msg.get("content", []) or []:
            tr = block.get("toolResult") if isinstance(block, dict) else None
            if tr:
                results_by_id[tr.get("toolUseId")] = tr.get("content")
    calls: list[dict] = []
    for msg in messages:
        for block in msg.get("content", []) or []:
            tu = block.get("toolUse") if isinstance(block, dict) else None
            if tu:
                calls.append(
                    {
                        "tool": tu.get("name"),
                        "input": tu.get("input"),
                        "result": results_by_id.get(tu.get("toolUseId")),
                    }
                )
    return calls


def memory_client(region: str):
    """The AgentCore Memory data-plane client (imported lazily so unit tests never need it)."""
    from bedrock_agentcore.memory import MemoryClient

    return MemoryClient(region_name=region)


def _text(item: Any) -> str:
    """The text of a Memory turn message or record, whichever shape it arrives in."""
    content = item.get("content") if isinstance(item, dict) else None
    if isinstance(content, dict):
        text = content.get("text", "")
        return text if isinstance(text, str) else ""
    return content if isinstance(content, str) else ""


def format_recall(turns: Any, memories: Any) -> str:
    """A context preamble from short-term turns and long-term records, or "" when there is nothing.

    Defensive about shape on purpose: recall is best-effort, so an unexpected payload yields less
    context, never an exception that breaks the turn.
    """
    lines: list[str] = []
    for turn in turns or []:
        if not isinstance(turn, list):
            continue
        for msg in turn:
            text = _text(msg)
            if text:
                lines.append(f"- ({msg.get('role', '?')}) {text}")
    for mem in memories or []:
        text = _text(mem)
        if text:
            lines.append(f"- {text}")
    if not lines:
        return ""
    return "Relevant prior context (from memory):\n" + "\n".join(lines)
