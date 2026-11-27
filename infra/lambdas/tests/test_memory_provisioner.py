# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the AgentCore Memory provisioner custom-resource handler.

Run with the infra venv:  .venv-infra/bin/python -m pytest infra/lambdas -q
"""

import importlib.util
import os

import pytest

_HERE = os.path.dirname(__file__)


def _load(module_name: str, rel_path: str):
    path = os.path.join(_HERE, "..", rel_path)
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


memory = _load("agentcore_memory_index", "deployment/agentcore_memory/index.py")


class _RNF(Exception):
    pass


class FakeClient:
    class exceptions:  # noqa: N801
        ResourceNotFoundException = _RNF

    def __init__(self, statuses=None, existing=None, delete_error=None):
        self._statuses = statuses or ["ACTIVE"]
        self._idx = 0
        self._existing = existing or {}
        self._delete_error = delete_error
        self.created_kwargs = None
        self.deleted = []

    def create_memory(self, **kwargs):
        self.created_kwargs = kwargs
        mid = "mem-123"
        self._existing[mid] = {
            "id": mid,
            "arn": f"arn:aws:bedrock-agentcore:...:memory/{mid}",
            "status": self._statuses[0],
        }
        return {"memory": self._existing[mid]}

    def get_memory(self, memoryId, **_kw):  # noqa: N803
        if memoryId not in self._existing:
            raise _RNF()
        m = dict(self._existing[memoryId])
        m["status"] = self._statuses[min(self._idx, len(self._statuses) - 1)]
        self._idx += 1
        return {"memory": m}

    def delete_memory(self, memoryId, **_kw):  # noqa: N803
        self.deleted.append(memoryId)
        if self._delete_error is not None:
            raise self._delete_error
        self._existing.pop(memoryId, None)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(memory.time, "sleep", lambda *_a, **_k: None)


# What AgentCoreStack passes: no MemoryExecutionRoleArn, because a built-in strategy needs no role.
_PROPS = {
    "MemoryName": "orderdesk_memory",
    "SemanticStrategyName": "support_semantic",
    "Namespace": "support/{actorId}/",
    "EventExpiryDays": "30",
}


def test_create_builds_semantic_strategy_and_waits_active(monkeypatch):
    fake = FakeClient(statuses=["CREATING", "ACTIVE"])
    monkeypatch.setattr(memory, "_client", lambda: fake)
    resp = memory.on_event({"RequestType": "Create", "ResourceProperties": _PROPS}, None)
    assert resp["PhysicalResourceId"] == "mem-123"
    assert resp["Data"]["MemoryArn"].endswith("memory/mem-123")
    k = fake.created_kwargs
    assert k["name"] == "orderdesk_memory"
    assert k["eventExpiryDuration"] == 30
    strat = k["memoryStrategies"][0]["semanticMemoryStrategy"]
    # namespaceTemplates, not the deprecated `namespaces`; trailing slash against prefix collisions.
    assert strat["namespaceTemplates"] == ["support/{actorId}/"]
    assert "namespaces" not in strat
    # A plain built-in strategy: no execution role is sent.
    assert "memoryExecutionRoleArn" not in k


def test_create_passes_an_execution_role_only_when_one_is_given(monkeypatch):
    # Kept for a built-in-with-overrides strategy, which runs a model in your account and needs one.
    fake = FakeClient(statuses=["ACTIVE"])
    monkeypatch.setattr(memory, "_client", lambda: fake)
    props = {**_PROPS, "MemoryExecutionRoleArn": "arn:aws:iam::111:role/mem"}
    memory.on_event({"RequestType": "Create", "ResourceProperties": props}, None)
    assert fake.created_kwargs["memoryExecutionRoleArn"] == "arn:aws:iam::111:role/mem"


def test_wait_active_raises_on_failed(monkeypatch):
    fake = FakeClient(statuses=["FAILED"])
    fake._existing["m"] = {"id": "m", "arn": "a", "status": "FAILED"}
    with pytest.raises(RuntimeError):
        memory._wait_active(fake, "m")


def test_update_reaffirms_existing_without_recreate(monkeypatch):
    fake = FakeClient(statuses=["ACTIVE"])
    fake._existing["mem-existing"] = {
        "id": "mem-existing",
        "arn": "arn:...:memory/mem-existing",
        "status": "ACTIVE",
    }
    monkeypatch.setattr(memory, "_client", lambda: fake)
    resp = memory.on_event(
        {
            "RequestType": "Update",
            "PhysicalResourceId": "mem-existing",
            "ResourceProperties": _PROPS,
        },
        None,
    )
    assert resp["PhysicalResourceId"] == "mem-existing"
    assert fake.created_kwargs is None  # did NOT create a replacement


def test_update_creates_when_old_id_missing(monkeypatch):
    fake = FakeClient(statuses=["ACTIVE"])
    monkeypatch.setattr(memory, "_client", lambda: fake)
    resp = memory.on_event(
        {"RequestType": "Update", "PhysicalResourceId": "gone", "ResourceProperties": _PROPS}, None
    )
    assert resp["PhysicalResourceId"] == "mem-123"
    assert fake.created_kwargs is not None


def test_update_propagates_control_plane_failure(monkeypatch):
    fake = FakeClient()
    fake.get_memory = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("ThrottlingException"))
    monkeypatch.setattr(memory, "_client", lambda: fake)
    with pytest.raises(RuntimeError, match="ThrottlingException"):
        memory.on_event(
            {"RequestType": "Update", "PhysicalResourceId": "mem", "ResourceProperties": _PROPS},
            None,
        )


def test_delete_waits_until_memory_is_gone(monkeypatch):
    fake = FakeClient()
    fake._existing["mem-9"] = {"id": "mem-9", "arn": "arn:mem-9", "status": "ACTIVE"}
    monkeypatch.setattr(memory, "_client", lambda: fake)

    resp = memory.on_event({"RequestType": "Delete", "PhysicalResourceId": "mem-9"}, None)

    assert resp == {"PhysicalResourceId": "mem-9"}
    assert fake.deleted == ["mem-9"]
    assert "mem-9" not in fake._existing


def test_wait_deleted_polls_deleting_until_not_found():
    fake = FakeClient()
    calls = iter(
        [
            {"memory": {"id": "mem-9", "status": "DELETING"}},
            {"memory": {"id": "mem-9", "status": "DELETING"}},
            _RNF("gone"),
        ]
    )

    def get_memory(**_kwargs):
        result = next(calls)
        if isinstance(result, Exception):
            raise result
        return result

    fake.get_memory = get_memory
    memory._wait_deleted(fake, "mem-9")


def test_delete_tolerates_only_already_gone(monkeypatch):
    fake = FakeClient(delete_error=_RNF("memory mem-9 not found"))
    monkeypatch.setattr(memory, "_client", lambda: fake)
    resp = memory.on_event({"RequestType": "Delete", "PhysicalResourceId": "mem-9"}, None)
    assert resp == {"PhysicalResourceId": "mem-9"}
    assert fake.deleted == ["mem-9"]


def test_delete_propagates_control_plane_failure(monkeypatch):
    fake = FakeClient(delete_error=RuntimeError("ThrottlingException"))
    monkeypatch.setattr(memory, "_client", lambda: fake)
    with pytest.raises(RuntimeError, match="ThrottlingException"):
        memory.on_event({"RequestType": "Delete", "PhysicalResourceId": "mem-9"}, None)
