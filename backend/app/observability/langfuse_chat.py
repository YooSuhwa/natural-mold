"""Chat observations contain timing and token counts, even before a turn has a verdict."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult


class ChatModelObservations(BaseCallbackHandler):
    """The SDK's general handler captures unchecked graph inputs, media and exceptions.

    Use lifecycle events alone for a conversation. A later policy decision cannot revoke
    a span which was already sent, including a child span for a tool or model call.
    """

    run_inline = True

    def __init__(self, client: Any, trace_id: str) -> None:
        self.client = client
        self.trace_id = trace_id
        self.pending: dict[UUID, Any] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        self.pending[run_id] = self.client.start_observation(
            as_type="generation",
            name="chat.model",
            trace_context={"trace_id": self.trace_id},
        )

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        span = self.pending.pop(run_id, None)
        if span is None:
            return
        try:
            counts: dict[str, int] = {}
            for batch in response.generations:
                for generation in batch:
                    usage = getattr(getattr(generation, "message", None), "usage_metadata", None)
                    if isinstance(usage, dict):
                        for key in ("input_tokens", "output_tokens", "total_tokens"):
                            if type(usage.get(key)) is int:
                                counts[key] = counts.get(key, 0) + usage[key]
            if counts:
                span.update(usage_details=counts)
        finally:
            span.end()

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        span = self.pending.pop(run_id, None)
        if span is not None:
            try:
                span.update(level="ERROR")
            finally:
                span.end()
