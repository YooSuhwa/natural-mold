"""Automatic recall as context messages (memory policy plan 15, 5.4-4).

Every recall of this chat rides each model call of the root agent, in front of the question it
was first sent with. The messages are added to the model request only: the graph state, the
checkpoint, the stored events and traces never hold them, and the system prompt stays the same
across turns (prompt caching). Children get none: this middleware is installed in the root
agent's slot only. Placed before the user's message, the guardrail's input check still reads
what the person typed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from langchain.agents.middleware import ModelRequest

from app.agent_runtime.runtime.placed_context import (
    PlacedRecall,
    RootContextMiddleware,
    current_question,
    put_back,
    still_told,
)

RECALL_MESSAGE_NAME = "moldy_recalled_memories"


def recall_text(day: str, lines: Iterable[str]) -> str:
    return "\n".join([f'<recalled_memories date="{day}">', *lines, "</recalled_memories>"])


class MemoryRecallMiddleware(RootContextMiddleware):
    message_name = RECALL_MESSAGE_NAME

    def __init__(self, recalls: Sequence[PlacedRecall]) -> None:
        super().__init__(None)
        self._recalls: list[tuple[str | None, PlacedRecall]] = [
            (item.question_id, item) for item in recalls if item.question_id and item.lines
        ]
        self._new = next((item for item in recalls if item.question_id is None), None)

    def _pin(self, request: ModelRequest) -> str | None:
        """A question that was recalled for before keeps its first recall."""
        new, self._new = self._new, None
        question = current_question(request)
        if new is None or question in dict(self._recalls):
            return None
        if new.lines:
            self._recalls.append((question, new))
        self._keep_question = new.keep_question
        return question

    def _request(self, request: ModelRequest) -> ModelRequest:
        """A memory is shown once, where the messages that are sent first have it."""
        shown = set()
        texts = []
        for question, recall in still_told(request, self._recalls):
            lines = [(ident, line) for ident, line in recall.lines if ident not in shown]
            shown.update(ident for ident, _ in lines)
            if lines:
                texts.append((question, recall_text(recall.day, [line for _, line in lines])))
        return put_back(request, texts, self.message_name)


__all__ = ["RECALL_MESSAGE_NAME", "MemoryRecallMiddleware", "recall_text"]
