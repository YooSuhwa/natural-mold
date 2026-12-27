"""Tool calls and model calls of a graph, as timing, state and token counts only."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from langgraph.errors import GraphBubbleUp
from opentelemetry.trace import Span

from .otlp import Trace, end, fail, set_json, set_values, start


class RunObservations(BaseCallbackHandler):
    """A policy may refuse a turn after its spans were sent, so no span carries its text.

    The model gateway writes the generation of its own calls (``Trace.claimed``). This writes the
    generation of a call that did not pass through it, without a cost.
    """

    run_inline = True

    def __init__(self, trace: Trace) -> None:
        self.trace = trace
        self.models: dict[UUID, datetime] = {}
        self.tools: dict[UUID, Span] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        self.models[run_id] = datetime.now(UTC)

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._generation(run_id)
        if span is None:
            return
        counts: dict[str, int] = {}
        for generation in (item for batch in response.generations for item in batch):
            usage = getattr(getattr(generation, "message", None), "usage_metadata", None) or {}
            for name, key in (("input", "input_tokens"), ("output", "output_tokens")):
                if type(usage.get(key)) is int:
                    counts[name] = counts.get(name, 0) + usage[key]
        if counts:
            set_json(span, "usage_details", counts)
        end(span)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._generation(run_id)
        if span is not None:
            fail(span, "model_failed")
            end(span)

    def _generation(self, run_id: UUID) -> Span | None:
        started = self.models.pop(run_id, None)
        if started is None or run_id in self.trace.claimed:
            self.trace.claimed.discard(run_id)
            return None
        return start(self.trace, "generation", "llm.chat", at=started)

    def on_tool_start(
        self, serialized: dict[str, Any], input_str: str, *, run_id: UUID, **kwargs: Any
    ) -> None:
        name = (serialized or {}).get("name") if self.trace.names else None
        span = start(self.trace, "tool", f"tool.{name or 'call'}")
        set_values(span, tool_call_id=kwargs.get("tool_call_id"))
        self.tools[run_id] = span

    def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        span = self.tools.pop(run_id, None)
        if span is None:
            return
        if getattr(output, "status", None) == "error":
            fail(span, "tool_failed")
        end(span)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        span = self.tools.pop(run_id, None)
        if span is None:
            return
        if isinstance(error, GraphBubbleUp):
            set_values(span, state="waiting")
        else:
            fail(span, "tool_failed")
        end(span)
