# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Reset OrderDesk AgentCore Memory to a clean slate for a fresh demo run.

Deletes ALL short-term events (per actor/session) and ALL long-term memory records for every actor
in the memory resource. The memory RESOURCE and its strategies are left intact — only the stored
content is cleared — so the long-term-memory capability the demo shows off is preserved; you just
start each dry run/demo without stale episodes (e.g. earlier refund attempts) polluting recall.

Run with admin credentials for the account, from the default profile (the prefix below unsets the
others), which can call the data-plane delete APIs the runtime role intentionally lacks:

  env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_DEFAULT_REGION -u AWS_ACCESS_KEY_ID \
      -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN AWS_REGION=us-west-2 \
      services/agent/.venv/bin/python scripts/session/reset_memory.py [memoryId]

With no argument the memory id is $MEMORY_ID if set (e.g. from /tmp/oc.env), else the
`<app>-agentcore` stack's `MemoryId` output, so it works in any account/region. Region comes from AWS_REGION (default
us-west-2) and the stack-name prefix from ORDERDESK_APP_NAME (default "orderdesk"); see _demo_env.py.
Pass an explicit id to override.
"""

import sys
from pathlib import Path

# The shared stack and Cognito helpers live with the verify scripts.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "verify"))
import _demo_env as env  # noqa: E402

c = env.client("bedrock-agentcore")


def _resolve_memory_id() -> str:
    """Resolve the live Memory id: $MEMORY_ID if set, else the agentcore stack's `MemoryId` output.

    So the script works in ANY account/region with no argument (a fresh deploy mints a new id). An
    explicit id can still be passed as argv[1] to override.
    """
    return env.memory_id()


def _paginate(fn, list_key, **kwargs):
    token = None
    while True:
        if token:
            kwargs["nextToken"] = token
        resp = fn(**kwargs)
        yield from resp.get(list_key, [])
        token = resp.get("nextToken")
        if not token:
            break


def reset(memory_id: str) -> None:
    actors = [a["actorId"] for a in _paginate(c.list_actors, "actorSummaries", memoryId=memory_id)]
    print(f"actors: {actors or '(none)'}")

    events_deleted = 0
    records_deleted = 0

    for actor_id in actors:
        # --- short-term: delete every event in every session for this actor ---
        sessions = [
            s["sessionId"]
            for s in _paginate(
                c.list_sessions, "sessionSummaries", memoryId=memory_id, actorId=actor_id
            )
        ]
        for session_id in sessions:
            for ev in _paginate(
                c.list_events, "events", memoryId=memory_id, actorId=actor_id, sessionId=session_id
            ):
                c.delete_event(
                    memoryId=memory_id,
                    actorId=actor_id,
                    sessionId=session_id,
                    eventId=ev["eventId"],
                )
                events_deleted += 1
        # --- long-term: delete every semantic record in this actor's namespace ---
        namespace = f"support/{actor_id}/"  # the agent's namespace, trailing slash included
        for rec in _paginate(
            c.list_memory_records, "memoryRecordSummaries", memoryId=memory_id, namespace=namespace
        ):
            c.delete_memory_record(memoryId=memory_id, memoryRecordId=rec["memoryRecordId"])
            records_deleted += 1

    print(f"deleted {events_deleted} events and {records_deleted} long-term records")
    print("memory reset complete — the memory resource + strategies remain intact")


if __name__ == "__main__":
    reset(sys.argv[1] if len(sys.argv) > 1 else _resolve_memory_id())
