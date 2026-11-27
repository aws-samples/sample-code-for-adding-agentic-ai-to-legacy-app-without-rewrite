# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Custom-resource handler: creates the OrderDesk AgentCore Memory.

- Short-term: raw session events (the agent's ``create_event`` / ``get_last_k_turns``), retained for
  ``eventExpiryDuration`` days.
- Long-term: a **semantic** strategy that extracts durable facts into namespace ``support/{actorId}/``,
  matching the agent's ``retrieve_memories`` namespace, for recall across sessions (the tickets tool,
  not Memory, answers "has this customer complained before?"). Configured through the current
  ``namespaceTemplates`` field.
- No execution role: a built-in strategy's extraction runs on the service side and needs none. An
  optional ``MemoryExecutionRoleArn`` is passed through if given, for a built-in-with-overrides
  strategy, which runs a model in your account.

Non-replacing by design: ``MemorySummary`` carries no name, so we can't find-by-name to clean a stale
orphan. Create makes the memory; Update re-affirms the existing one (config is static for the demo --
so changing the namespace or the strategy takes a fresh memory, i.e. destroy and redeploy);
Delete removes it by id and waits for the asynchronous control-plane operation to reach not-found,
so a completed stack destroy cannot leave a same-named Memory racing the next deploy. If a first
Create fails and orphans a same-named memory, delete it manually (rare) — a name conflict cannot be
auto-resolved without a name in the list API.
"""

import logging
import time

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_TERMINAL_OK = {"ACTIVE"}
_TERMINAL_BAD = {"FAILED"}


def _client():
    return boto3.client("bedrock-agentcore-control")


def _wait_active(c, memory_id: str, tries: int = 72) -> dict:
    for _ in range(tries):
        m = c.get_memory(memoryId=memory_id)["memory"]
        status = m.get("status")
        if status in _TERMINAL_OK:
            return m
        if status in _TERMINAL_BAD:
            raise RuntimeError(f"memory {memory_id} status={status}: {m.get('failureReason')}")
        time.sleep(5)
    raise TimeoutError(f"memory {memory_id} not ACTIVE")


def _wait_deleted(c, memory_id: str, tries: int = 120) -> None:
    """Wait until the asynchronous DeleteMemory operation reaches not-found."""
    for _ in range(tries):
        try:
            memory = c.get_memory(memoryId=memory_id)["memory"]
        except c.exceptions.ResourceNotFoundException:
            return
        status = memory.get("status", "UNKNOWN")
        logger.info("waiting for memory %s deletion (status=%s)", memory_id, status)
        time.sleep(5)
    raise TimeoutError(f"memory {memory_id} still exists after delete")


def _create(c, props: dict) -> dict:
    kwargs = {
        "name": props["MemoryName"],
        "eventExpiryDuration": int(props.get("EventExpiryDays", 30)),
        "description": "OrderDesk assist memory (short-term events + semantic long-term)",
        "memoryStrategies": [
            {
                "semanticMemoryStrategy": {
                    "name": props["SemanticStrategyName"],
                    "namespaceTemplates": [props["Namespace"]],
                }
            }
        ],
    }
    role = props.get("MemoryExecutionRoleArn")
    if role:
        kwargs["memoryExecutionRoleArn"] = role
    m = c.create_memory(**kwargs)["memory"]
    _wait_active(c, m["id"])
    return m


def _out(m: dict) -> dict:
    return {"PhysicalResourceId": m["id"], "Data": {"MemoryId": m["id"], "MemoryArn": m["arn"]}}


def on_event(event, _context):
    request_type = event["RequestType"]
    props = event.get("ResourceProperties", {})
    c = _client()

    if request_type == "Create":
        return _out(_create(c, props))

    if request_type == "Update":
        # Config is static for the demo: re-affirm the existing memory rather than replacing it.
        pid = event.get("PhysicalResourceId", "")
        try:
            m = c.get_memory(memoryId=pid)["memory"]
            return _out(m)
        except c.exceptions.ResourceNotFoundException:
            return _out(_create(c, props))

    if request_type == "Delete":
        pid = event.get("PhysicalResourceId", "")
        if pid:
            try:
                c.delete_memory(memoryId=pid)
            except c.exceptions.ResourceNotFoundException:
                return {"PhysicalResourceId": pid}
            _wait_deleted(c, pid)
        return {"PhysicalResourceId": pid}

    return {"PhysicalResourceId": event.get("PhysicalResourceId", "")}
