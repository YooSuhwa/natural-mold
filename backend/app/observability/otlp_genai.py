"""Spans for a second OTLP backend, renamed to the OpenTelemetry GenAI convention.

The names change on a copy. Langfuse still gets no ``gen_ai.*``, which would price a call twice.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode

OBSERVATION: Final = "langfuse.observation."
SCOPE: Final = "langfuse.trace.metadata.moldy_"
TOOL_SPAN: Final = "tool."
LANGSMITH_NAMES: Final = {
    "langsmith.metadata.thread_id": "gen_ai.conversation.id",
    "gen_ai.system": "gen_ai.provider.name",
}
OPERATIONS: Final = {"agent": "invoke_agent", "generation": "chat", "tool": "execute_tool"}
NAMED_AFTER: Final = {
    "invoke_agent": "gen_ai.agent.name",
    "chat": "gen_ai.request.model",
    "execute_tool": "gen_ai.tool.name",
}


def _span_name(name: str, new: dict[str, Any]) -> str:
    """The names of the convention: ``chat {model}``, ``execute_tool {tool}`` and so on."""
    operation = new.get("gen_ai.operation.name")
    if operation is None:
        return name
    detail = new.get(NAMED_AFTER[operation])
    return f"{operation} {detail}" if detail else operation


def _renamed(old: dict[str, Any], name: str) -> dict[str, Any]:
    """Langfuse leaves the cached tokens out of ``input``. The convention counts them in."""
    kind = old.get(OBSERVATION + "type")
    new: dict[str, Any] = {
        "gen_ai.operation.name": OPERATIONS.get(str(kind)),
        "gen_ai.conversation.id": old.get("langfuse.session.id"),
        "gen_ai.agent.id": old.get(SCOPE + "agent_id"),
        "deployment.environment.name": old.get("langfuse.environment"),
    }
    if kind == "agent" and (child := old.get(OBSERVATION + "metadata.child_id")):
        new["gen_ai.agent.id"] = child
    elif kind == "agent":
        new["gen_ai.agent.name"] = old.get(SCOPE + "agent_name")
    if kind == "generation":
        counts = json.loads(old.get(OBSERVATION + "usage_details") or "{}")
        read = counts.get("cache_read_input_tokens", 0)
        written = counts.get("cache_creation_input_tokens", 0)
        new |= {
            "gen_ai.request.model": old.get(OBSERVATION + "model.name"),
            "gen_ai.provider.name": old.get(OBSERVATION + "metadata.provider"),
        }
        if counts:
            new |= {
                "gen_ai.usage.input_tokens": counts.get("input", 0) + read + written,
                "gen_ai.usage.output_tokens": counts.get("output", 0),
                "gen_ai.usage.cache_read.input_tokens": read or None,
                "gen_ai.usage.cache_write.input_tokens": written or None,
            }
    if kind == "tool":
        new["gen_ai.tool.name"] = name.removeprefix(TOOL_SPAN)
        new["gen_ai.tool.call.id"] = old.get(OBSERVATION + "metadata.tool_call_id")
    new |= {
        "moldy." + key.removeprefix(SCOPE): v for key, v in old.items() if key.startswith(SCOPE)
    }
    return {key: value for key, value in new.items() if value is not None}


def _copy(span: ReadableSpan, also: Mapping[str, str]) -> ReadableSpan:
    old = dict(span.attributes or {})
    new = _renamed(old, span.name)
    new |= {name: new[known] for name, known in also.items() if known in new}
    status = span.status
    if old.get(OBSERVATION + "level") == "ERROR":
        status = Status(StatusCode.ERROR)
        new["error.type"] = old.get(OBSERVATION + "status_message") or "_OTHER"
    return ReadableSpan(
        name=_span_name(span.name, new),
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=new,
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class GenAiExporter(SpanExporter):
    """``also`` repeats a value under one more name, for a backend that reads only that name.

    LangSmith groups a conversation by ``thread_id`` and takes the provider from ``gen_ai.system``.
    """

    def __init__(self, inner: SpanExporter, also: Mapping[str, str] | None = None) -> None:
        self.inner = inner
        self.also = also or {}

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.inner.export([_copy(span, self.also) for span in spans])

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)
