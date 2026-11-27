# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from types import SimpleNamespace

from app.agent import run_agent
from app.config import AgentConfig
from app.plumbing import extract_tool_calls, format_recall


class FakeMCPClient:
    def __init__(self):
        self.entered = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *_a):
        return False

    def list_tools_sync(self):
        return ["getOrder", "createRefund"]


class FakeAgent:
    """A positional-call fake for the external Strands Agent interface."""

    def __init__(self, messages, reply):
        self.messages = messages
        self._reply = reply
        self.prompt = None
        self.tools = None

    def __call__(self, prompt):
        self.prompt = prompt
        return SimpleNamespace(message={"role": "assistant", "content": [{"text": self._reply}]})


_CFG = AgentConfig(
    agentcore_gateway_mcp_url="https://gw.example/mcp",
    model_id="m",
    region="us-west-2",
    memory_id=None,
)

_MESSAGES = [
    {
        "role": "assistant",
        "content": [
            {"toolUse": {"toolUseId": "t1", "name": "getOrder", "input": {"order_id": 10473}}}
        ],
    },
    {
        "role": "user",
        "content": [{"toolResult": {"toolUseId": "t1", "content": [{"text": "late"}]}}],
    },
]


def test_run_agent_relays_access_token_unchanged_and_returns_trace():
    captured = {}

    def client_factory(config, access_token, turn_id):
        captured["access_token"] = access_token
        captured["turn_id"] = turn_id
        captured["url"] = config.agentcore_gateway_mcp_url
        return FakeMCPClient()

    def agent_factory(config, tools):
        captured["tools"] = tools
        return FakeAgent(_MESSAGES, "Order 10473 is late.")

    out = run_agent(
        "What's happening with order 10473?",
        "USER-JWT-123",
        conversation_id="s1",
        turn_id="turn-abc-123",
        config=_CFG,
        client_factory=client_factory,
        agent_factory=agent_factory,
    )

    assert captured["access_token"] == "USER-JWT-123"  # exact end-user access-token relay
    assert captured["turn_id"] == "turn-abc-123"  # the refund key is derived from it
    assert captured["tools"] == ["getOrder", "createRefund"]
    assert out["reply"] == "Order 10473 is late."
    assert out["conversationId"] == "s1"
    assert out["toolCalls"] == [
        {"tool": "getOrder", "input": {"order_id": 10473}, "result": [{"text": "late"}]}
    ]


def _jwt(claims: dict) -> str:
    """An unsigned JWT-shaped string; run_agent reads it only after the Gateway accepts it."""
    import base64
    import json

    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{body}.sig"


class FakeMemory:
    def __init__(self, events):
        self.events = events

    def recall_context(self, rep_subject_id, conversation_id, user_message):
        self.events.append(("recall", rep_subject_id))
        return ""

    def record(self, rep_subject_id, conversation_id, user_message, reply):
        self.events.append(("record", rep_subject_id))


def test_memory_is_keyed_on_access_token_rep_subject_after_gateway_acceptance():
    """Memory uses the access token's `sub` only after `tools/list` (the Gateway's JWT check).

    There is no rep-subject parameter on run_agent, so an invoker cannot name another rep's memory.
    """
    events = []

    class OrderedClient(FakeMCPClient):
        def list_tools_sync(self):
            events.append(("list_tools", None))
            return super().list_tools_sync()

    run_agent(
        "hi",
        _jwt({"sub": "68819350-6081-7004-a1b2-000000000001"}),
        conversation_id="s1",
        config=_CFG,
        client_factory=lambda _config, _access_token, _turn_id: OrderedClient(),
        agent_factory=lambda _config, _tools: FakeAgent([], "ok"),
        memory=FakeMemory(events),
    )
    mary_rep_subject_id = "68819350-6081-7004-a1b2-000000000001"
    assert events == [
        ("list_tools", None),
        ("recall", mary_rep_subject_id),
        ("record", mary_rep_subject_id),
    ]


def test_a_rejected_access_token_never_reaches_memory():
    events = []

    class RejectingClient(FakeMCPClient):
        def list_tools_sync(self):
            raise PermissionError("401 from the Gateway")

    try:
        run_agent(
            "hi",
            _jwt({"sub": "68819350-6081-7004-a1b2-000000000001"}),
            config=_CFG,
            client_factory=lambda _config, _access_token, _turn_id: RejectingClient(),
            agent_factory=lambda _config, _tools: FakeAgent([], "ok"),
            memory=FakeMemory(events),
        )
    except PermissionError:
        pass
    assert events == []


def test_an_access_token_without_a_rep_subject_id_skips_memory():
    events = []
    run_agent(
        "hi",
        "not-a-jwt",
        config=_CFG,
        client_factory=lambda _config, _access_token, _turn_id: FakeMCPClient(),
        agent_factory=lambda _config, _tools: FakeAgent([], "ok"),
        memory=FakeMemory(events),
    )
    assert events == []


def test_extract_tool_calls_pairs_use_with_result():
    calls = extract_tool_calls(_MESSAGES)
    assert len(calls) == 1
    assert calls[0]["tool"] == "getOrder"
    assert calls[0]["result"] == [{"text": "late"}]


def test_extract_tool_calls_empty_when_no_tools():
    assert extract_tool_calls([{"role": "assistant", "content": [{"text": "hi"}]}]) == []


def test_the_model_gets_exactly_the_gateways_tools():
    """The Gateway decides which tools exist; the agent adds none of its own. The tool surface is
    therefore controlled in one place (the target's ingested spec), which is what Step 2b's approved
    list relies on."""
    captured = {}

    def agent_factory(config, tools):
        captured["tools"] = tools
        return FakeAgent(_MESSAGES, "ok")

    run_agent(
        "hi",
        "T",
        config=_CFG,
        client_factory=lambda _config, _access_token, _turn_id: FakeMCPClient(),
        agent_factory=agent_factory,
    )
    assert captured["tools"] == ["getOrder", "createRefund"]


# --- system prompt: the [redacted] contract -------------------------------------------------------


def test_system_prompt_teaches_the_agent_what_redacted_means():
    """Pins the `[redacted]` rule that the Gateway RESPONSE interceptor depends on.

    The interceptor replaces customer contact fields with the literal string ``[redacted]`` rather
    than deleting them, and the session states that the agent therefore "tells the rep to look in
    the console" instead of inventing a value. That is only true because the prompt says so.
    Without this test, removing the rule would silently turn a claim the session makes into a
    prediction about model behaviour — so it is pinned like any other behaviour.
    """
    from app.prompt import SYSTEM_PROMPT, system_prompt

    for text in (SYSTEM_PROMPT, system_prompt()):
        assert "[redacted]" in text
        lowered = text.lower()
        # Must be framed as withheld-but-present, not absent.
        assert "not permitted to see it" in lowered
        # Must forbid inventing a value and forbid claiming the field is empty.
        assert "never guess" in lowered
        assert "has no email" in lowered
        # Must route the rep somewhere they are allowed to look.
        assert "console" in lowered


def test_system_prompt_allows_one_refund_call_per_request():
    """A second, *different* refund call in one turn is the one path nothing else holds: a repeat
    reuses the interceptor's derived key, retries are off, the worker's claim stops a redelivery.
    The session says a prompt instruction is what holds it, so the instruction is pinned here."""
    from app.prompt import SYSTEM_PROMPT

    lowered = SYSTEM_PROMPT.lower()
    assert "at most once" in lowered
    assert "never call it again" in lowered


def test_system_prompt_keeps_the_refund_reason_to_what_the_tools_showed():
    """The reason is stored on the refund, and runs on the stack wrote "Order delivered", "order
    arrived 3 days past…" and "order arrived late" for an order in transit. So the prompt keeps the
    reason to the rep's request and what the tools returned, and names the idiom."""
    from app.prompt import SYSTEM_PROMPT

    lowered = " ".join(SYSTEM_PROMPT.lower().split())
    assert "keep the refund's reason short: the charge and why" in lowered
    assert (
        "an order with no delivery date has not arrived: never say it arrived "
        "(even 'arrived late'), was delivered or was received" in lowered
    )


def test_format_recall_ignores_shapes_it_does_not_understand():
    """Recall is best-effort: a malformed payload yields less context, never an exception."""
    assert format_recall(None, None) == ""
    assert format_recall(["not-a-turn", [42, {"content": 7}]], [{"content": None}, "x"]) == ""
    assert "(USER) hi" in format_recall([[{"role": "USER", "content": {"text": "hi"}}]], [])


def test_list_all_tools_follows_the_pagination_cursor():
    """One `list_tools_sync()` call returns one page; a Gateway with many tools paginates, and a
    single call would silently hide the rest from the model."""
    from app.plumbing import list_all_tools

    class Page(list):
        def __init__(self, items, token=None):
            super().__init__(items)
            self.pagination_token = token

    class PagingClient:
        def __init__(self):
            self.calls = []

        def list_tools_sync(self, pagination_token=None):
            self.calls.append(pagination_token)
            return {None: Page(["a", "b"], "p2"), "p2": Page(["c"], "p3"), "p3": Page(["d"])}[
                pagination_token
            ]

    client = PagingClient()
    assert list_all_tools(client) == ["a", "b", "c", "d"]
    assert client.calls == [None, "p2", "p3"]
    # A plain list (no cursor) is one page.
    assert list_all_tools(FakeMCPClient()) == ["getOrder", "createRefund"]


def test_default_client_sends_the_turn_id_on_every_gateway_call(monkeypatch):
    """The interceptor derives the refund's Idempotency-Key from this header."""
    import strands.tools.mcp as mcp

    from app import agent

    seen = {}
    monkeypatch.setattr(mcp, "MCPClient", lambda **kw: seen.update(kw) or FakeMCPClient())
    agent._default_client_factory(_CFG, "TOKEN", "turn-7")
    assert seen["headers"] == {"Authorization": "Bearer TOKEN", "X-OrderDesk-Turn-Id": "turn-7"}

    agent._default_client_factory(_CFG, "TOKEN", None)
    assert seen["headers"] == {"Authorization": "Bearer TOKEN"}
