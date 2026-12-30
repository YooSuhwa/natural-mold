"""Per-run trace context (split from ``langfuse``; re-exported there)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace as otel

from app.observability.langfuse_chat import RunObservations
from app.observability.langfuse_redaction import capture_io_enabled, redact_payload
from app.observability.langsmith import langsmith_bodies

from .otlp import CURRENT, Trace, fail, observe, set_json


def _failure_code(error: BaseException, default: str) -> str:
    from app.agent_runtime.run_error_codes import run_error_code

    return run_error_code(error, default)


def run_failed(error: BaseException) -> None:
    """Put the code of a failed run on its top span: a list of traces shows only that one.

    A stream that already began ends with an error event instead of raising, so its runner
    calls this itself.
    """
    trace, span = CURRENT.get(), otel.get_current_span()
    if trace is not None and span.get_span_context().trace_id == int(trace.trace_id, 16):
        fail(span, _failure_code(error, "stream_error"))


@dataclass(frozen=True)
class LangfuseTraceRecord:
    provider: str
    trace_id: str
    trace_url: str | None = None


@dataclass
class LangfuseRunContext:
    enabled: bool
    trace: LangfuseTraceRecord | None = None
    spans: Trace | None = None
    metadata: dict[str, Any] | None = None
    tags: list[str] | None = None
    root_name: str = "agent.chat"
    chat: bool = True

    def configure_config(self, config: dict[str, Any]) -> Any:
        if self.spans is None:
            return config
        merged = dict(config)
        merged["callbacks"] = [*(merged.get("callbacks") or []), RunObservations(self.spans)]
        merged["metadata"] = {**(merged.get("metadata") or {}), **(self.metadata or {})}
        merged["tags"] = list(dict.fromkeys([*(merged.get("tags") or []), *(self.tags or [])]))
        return merged

    @contextmanager
    def activate(
        self, *, input_payload: Any | None = None, output_payload: Any | None = None
    ) -> Iterator[None]:
        """A conversation's text never leaves. Other runs send it only when the setting says so."""
        with langsmith_bodies(chat=self.chat), self._spans(input_payload, output_payload):
            yield

    @contextmanager
    def _spans(self, input_payload: Any | None, output_payload: Any | None) -> Iterator[None]:
        if self.spans is None:
            yield
            return
        current = CURRENT.set(self.spans)
        try:
            with observe(self.spans, "agent", self.root_name) as span:
                if not self.chat and capture_io_enabled():
                    for name, body in (("input", input_payload), ("output", output_payload)):
                        if body is not None:
                            set_json(span, name, redact_payload(body))
                try:
                    yield
                except Exception as error:
                    fail(span, _failure_code(error, "runtime_error"))
                    raise
        finally:
            with suppress(ValueError):
                CURRENT.reset(current)
