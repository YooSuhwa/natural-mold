"""Automatic recall as a one-off context message (memory policy plan 15, 5.4-4).

The block computed at run start rides every model call of the root agent, placed just
before the latest user message. It is added to the model request only: the graph state,
the checkpoint, the stored events and traces never hold it, and the system prompt stays
the same across turns (prompt caching). Children get none: this middleware is installed in
the root agent's slot only. Placed before the user's message, the guardrail's input check
still reads what the person typed.
"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import AnyMessage

from app.agent_runtime.runtime.root_context import RootContextMiddleware, with_context

RECALL_MESSAGE_NAME = "moldy_recalled_memories"


def with_recall(messages: Sequence[AnyMessage], block: str) -> list[AnyMessage]:
    return with_context(messages, block, RECALL_MESSAGE_NAME)


class MemoryRecallMiddleware(RootContextMiddleware):
    message_name = RECALL_MESSAGE_NAME


__all__ = ["RECALL_MESSAGE_NAME", "MemoryRecallMiddleware", "with_recall"]
