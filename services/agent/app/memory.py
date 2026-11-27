# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AgentCore Memory: two reads and one write.

- Short-term: the last K turns of this conversation, so "refund it" knows what "it" is.
- Long-term: semantic recall of what earlier conversations distilled, in this rep's namespace.

Both reads are best-effort: if Memory is unavailable, recall returns "" and the turn proceeds, so a
memory hiccup degrades an answer and never breaks one.
"""

import logging
from functools import cached_property

from .plumbing import format_recall, memory_client

logger = logging.getLogger(__name__)


def _namespace(rep_subject_id: str) -> str:
    # One rep's long-term records. The rep subject ID is the verified token's `sub`, never
    # anything a caller or model supplies. The trailing slash is what AWS's docs recommend.
    return f"support/{rep_subject_id}/"


class Memory:
    def __init__(self, memory_id: str, region: str, client=None):
        self.memory_id = memory_id
        self.region = region
        self._injected = client

    @cached_property
    def client(self):
        return self._injected if self._injected is not None else memory_client(self.region)

    def recall_context(
        self, rep_subject_id: str, conversation_id: str | None, user_message: str
    ) -> str:
        """A context preamble from short- and long-term memory, or ""."""
        turns, memories = [], []
        try:
            if conversation_id:
                # AgentCore names these required SDK parameters actor_id and session_id. Map the
                # app's verified rep subject ID and browser conversation ID only at this boundary.
                turns = self.client.get_last_k_turns(
                    memory_id=self.memory_id,
                    actor_id=rep_subject_id,
                    session_id=conversation_id,
                    k=5,
                )
        except Exception as exc:  # noqa: BLE001 — recall is best-effort
            logger.warning("short-term recall failed (%s)", type(exc).__name__)
        try:
            memories = self.client.retrieve_memories(
                self.memory_id,
                namespace=_namespace(rep_subject_id),
                query=user_message,
                # AgentCore's actor_id parameter receives the verified rep subject ID.
                actor_id=rep_subject_id,
                top_k=3,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("long-term recall failed (%s)", type(exc).__name__)
        return format_recall(turns, memories)

    def record(
        self,
        rep_subject_id: str,
        conversation_id: str | None,
        user_message: str,
        assistant_message: str,
    ):
        """Persist the turn — the rep's message and the reply, not the tool results. Best-effort."""
        if not conversation_id:
            return
        try:
            # AgentCore names these required SDK parameters actor_id and session_id. Map the app's
            # verified rep subject ID and browser conversation ID only at this boundary.
            self.client.create_event(
                memory_id=self.memory_id,
                actor_id=rep_subject_id,
                session_id=conversation_id,
                messages=[(user_message, "USER"), (assistant_message, "ASSISTANT")],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("memory record failed (%s)", type(exc).__name__)
