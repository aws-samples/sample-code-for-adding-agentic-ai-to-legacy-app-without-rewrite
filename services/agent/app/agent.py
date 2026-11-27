# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""One agent turn: Gateway tools as the signed-in rep, that rep's memory, then the record.

The factories are injectable so the orchestration can be unit-tested without live Bedrock or a live
Gateway. Supporting code lives in ``plumbing.py``, so this file reads as the integration itself.
"""

from collections.abc import Callable
from typing import Any

from .config import AgentConfig
from .plumbing import (
    default_memory,
    extract_tool_calls,
    list_all_tools,
    rep_subject_from_access_token,
    reply_text,
)
from .prompt import system_prompt


def _default_client_factory(config: AgentConfig, access_token: str, turn_id: str | None) -> Any:
    """An MCP client relaying the rep's unchanged access token and this turn ID."""
    from strands.tools.mcp import MCPClient

    if not config.agentcore_gateway_mcp_url:
        raise RuntimeError("AGENTCORE_GATEWAY_MCP_URL is not configured")
    headers = {"Authorization": f"Bearer {access_token}"}
    if turn_id:
        # On every Gateway call of the turn. The interceptor derives the refund's Idempotency-Key
        # from it, so the same refund asked twice in one turn is one refund.
        headers["X-OrderDesk-Turn-Id"] = turn_id
    return MCPClient(url=config.agentcore_gateway_mcp_url, headers=headers)


def _default_agent_factory(config: AgentConfig, tools: list) -> Any:
    from strands import Agent
    from strands.models import BedrockModel

    model = BedrockModel(model_id=config.model_id, region_name=config.region)
    # Built per turn so the agent always has the current date (see prompt.system_prompt).
    # callback_handler=None: Strands' default prints every reply to stdout, and on Runtime
    # stdout is a log.
    return Agent(model=model, tools=tools, system_prompt=system_prompt(), callback_handler=None)


def run_agent(
    user_message: str,
    access_token: str,
    conversation_id: str | None = None,
    *,
    turn_id: str | None = None,
    config: AgentConfig | None = None,
    client_factory: Callable[[AgentConfig, str, str | None], Any] | None = None,
    agent_factory: Callable[[AgentConfig, list], Any] | None = None,
    memory: Any | None = None,
) -> dict:
    """Run the assist for one turn. Returns {reply, toolCalls, conversationId}."""
    config = config or AgentConfig.from_env()
    memory = memory if memory is not None else default_memory(config)

    client = (client_factory or _default_client_factory)(config, access_token, turn_id)
    with client:
        # The Gateway decides which tools exist, so this code doesn't change when the app grows.
        # Listing them is also the first call its JWT authorizer checks: past this line the exact
        # relayed access token is valid, and its Cognito `sub` is the rep subject ID for memory.
        tools = list_all_tools(client)
        rep_subject_id = rep_subject_from_access_token(access_token)

        model_input = user_message
        if memory is not None and rep_subject_id:
            context = memory.recall_context(rep_subject_id, conversation_id, user_message)
            if context:
                model_input = f"{context}\n\n{user_message}"

        agent = (agent_factory or _default_agent_factory)(config, tools)
        result = agent(model_input)
        messages = getattr(agent, "messages", []) or []
        reply = reply_text(result)

    if memory is not None and rep_subject_id:
        memory.record(rep_subject_id, conversation_id, user_message, reply)

    return {
        "reply": reply,
        "toolCalls": extract_tool_calls(messages),
        "conversationId": conversation_id,
    }
