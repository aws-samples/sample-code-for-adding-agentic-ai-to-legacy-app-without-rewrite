# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import base64
import json

from app.agent import run_agent
from app.config import AgentConfig
from app.memory import Memory
from tests.test_agent import _MESSAGES, FakeAgent, FakeMCPClient

# A JWT-shaped access token for Mary: run_agent reads its `sub` after the fake Gateway lists tools.
_MARY_SUB = "68819350-6081-7004-a1b2-000000000001"
_MARY_ACCESS_TOKEN = (
    "eyJhbGciOiJub25lIn0."
    + base64.urlsafe_b64encode(json.dumps({"sub": _MARY_SUB}).encode()).decode().rstrip("=")
    + ".sig"
)

_CFG = AgentConfig(
    agentcore_gateway_mcp_url="https://gw.example/mcp",
    model_id="m",
    region="us-west-2",
    memory_id="mem-1",
)


class FakeMemoryClient:
    """A fake of AgentCore Memory, retaining its actor_id/session_id parameter names."""

    def __init__(self):
        self.events = []

    def get_last_k_turns(self, memory_id, actor_id, session_id, k=5):
        return [[{"role": "USER", "content": {"text": "earlier: order 10473"}}]]

    def retrieve_memories(self, memory_id, namespace=None, query=None, actor_id=None, top_k=3):
        return [{"content": {"text": "Customer Martha previously reported a late delivery."}}]

    def create_event(self, memory_id, actor_id, session_id, messages):
        self.events.append((actor_id, session_id, messages))
        return {"eventId": "e1"}


def test_recall_context_formats_short_and_long_term():
    memory = Memory("mem-1", "us-west-2", client=FakeMemoryClient())
    context = memory.recall_context("mary_major@example.com", "s1", "any complaints?")
    assert "prior context" in context.lower()
    assert "order 10473" in context
    assert "late delivery" in context


def test_long_term_recall_reads_one_reps_namespace_ending_in_a_slash():
    """The long-term read names exactly one rep's namespace, built from the access token's `sub`,
    with the trailing slash AWS's docs recommend. Measured on the live service, the read's namespace
    is an exact match, so `support/<id>/` never reads a longer ID's records either way.
    """
    seen = {}

    class Recording(FakeMemoryClient):
        def retrieve_memories(self, memory_id, namespace=None, query=None, actor_id=None, top_k=3):
            seen["namespace"] = namespace
            return []

    Memory("mem-1", "us-west-2", client=Recording()).recall_context(_MARY_SUB, "s1", "q")
    assert seen["namespace"] == f"support/{_MARY_SUB}/"


def test_recall_context_tolerates_client_errors():
    class Boom:
        def get_last_k_turns(self, *args, **kwargs):
            raise RuntimeError("down")

        def retrieve_memories(self, *args, **kwargs):
            raise RuntimeError("down")

    memory = Memory("mem-1", "us-west-2", client=Boom())
    assert memory.recall_context("mary_major@example.com", "s1", "q") == ""


def test_run_agent_injects_context_and_records():
    fake_client = FakeMemoryClient()
    memory = Memory("mem-1", "us-west-2", client=fake_client)
    captured = {}

    def client_factory(config, access_token, turn_id):
        return FakeMCPClient()

    # Wrap the external Strands-style fake to capture the model input it receives.
    class CapturingAgent(FakeAgent):
        def __call__(self, model_input):
            captured["model_input"] = model_input
            return super().__call__(model_input)

    out = run_agent(
        "Has this customer complained before?",
        _MARY_ACCESS_TOKEN,
        conversation_id="s1",
        config=_CFG,
        client_factory=client_factory,
        agent_factory=lambda config, tools: CapturingAgent(_MESSAGES, "Yes, once."),
        memory=memory,
    )

    # Prior context was injected ahead of the user message in the model input.
    assert "prior context" in captured["model_input"].lower()
    assert captured["model_input"].strip().endswith("Has this customer complained before?")
    # The turn was persisted to memory.
    assert len(fake_client.events) == 1
    rep_subject_id, conversation_id, messages = fake_client.events[0]
    assert rep_subject_id == _MARY_SUB and conversation_id == "s1"
    assert messages[0][1] == "USER" and messages[1][1] == "ASSISTANT"
    assert out["reply"] == "Yes, once."


def test_run_agent_without_memory_is_noop():
    out = run_agent(
        "hi",
        _MARY_ACCESS_TOKEN,
        conversation_id="s1",
        config=AgentConfig(
            agentcore_gateway_mcp_url="https://gw/mcp",
            model_id="m",
            region="us-west-2",
            memory_id=None,
        ),
        client_factory=lambda _config, _access_token, _turn_id: FakeMCPClient(),
        agent_factory=lambda _config, _tools: FakeAgent(_MESSAGES, "hello"),
        memory=None,
    )
    assert out["reply"] == "hello"
