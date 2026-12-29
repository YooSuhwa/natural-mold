"""Send finished spans to Langfuse over OTLP.

The provider is Moldy's own and never becomes the process-wide one, so a library that is
instrumented elsewhere cannot add its spans, bodies included, to a run's trace.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from opentelemetry import trace as otel
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.config import settings

logger = logging.getLogger(__name__)
TRACES_PATH: Final = "/api/public/otel/v1/traces"
OBSERVATION: Final = "langfuse.observation."
UNTRACED: Final = frozenset({"private_chat", "room_router", "skill_eval_paid"})

_provider: TracerProvider | None = None
_provider_key: tuple[Any, ...] | None = None


@dataclass(frozen=True, slots=True)
class Trace:
    """``attributes`` go on every span: Langfuse filters spans, not traces."""

    trace_id: str
    attributes: Mapping[str, Any] = field(default_factory=dict)
    names: bool = True
    claimed: set[UUID] = field(default_factory=set)


CURRENT: ContextVar[Trace | None] = ContextVar("moldy_trace", default=None)
_NEW_ROOT: ContextVar[int | None] = ContextVar("moldy_new_root", default=None)


class _TraceIds(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        return _NEW_ROOT.get() or super().generate_trace_id()


def base_url() -> str:
    return settings.langfuse_base_url.rstrip("/")


def enabled() -> bool:
    return settings.langfuse_enabled is not False and bool(
        settings.langfuse_public_key and settings.langfuse_secret_key and base_url()
    )


def trace_id_of(run_id: str) -> str:
    """The same number as the Langfuse SDK made, so links stored earlier still match."""
    return hashlib.sha256(run_id.encode()).digest()[:16].hex()


def _exporter() -> SpanExporter:
    pair = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key}".encode()
    return OTLPSpanExporter(
        endpoint=base_url() + TRACES_PATH,
        headers={
            "authorization": "Basic " + base64.b64encode(pair).decode(),
            "x-langfuse-ingestion-version": "4",
        },
        timeout=5,
    )


def _tracer() -> otel.Tracer:
    global _provider, _provider_key

    rate = max(0.0, min(1.0, settings.langfuse_sample_rate))
    key = (base_url(), settings.langfuse_public_key, settings.langfuse_secret_key, rate)
    if _provider is None or key != _provider_key:
        if _provider is not None:
            _provider.shutdown()
        _provider = TracerProvider(
            sampler=ParentBased(TraceIdRatioBased(rate)),
            resource=Resource({"service.name": "moldy"}),
            id_generator=_TraceIds(),
        )
        _provider.add_span_processor(BatchSpanProcessor(_exporter()))
        _provider_key = key
    return _provider.get_tracer("moldy")


def flush() -> None:
    if _provider is not None:
        _provider.force_flush(5000)


def _nanoseconds(at: datetime | None) -> int | None:
    if at is None:
        return None
    aware = at if at.tzinfo else at.replace(tzinfo=UTC)
    return int(aware.timestamp() * 1_000_000) * 1000


def set_values(span: otel.Span, **values: Any) -> None:
    """Metadata of one span: identifiers, counts and states, never text a person wrote."""
    for name, value in values.items():
        if value is None:
            continue
        plain = value if isinstance(value, str | bool | int | float) else str(value)
        span.set_attribute(f"{OBSERVATION}metadata.{name}", plain)


def set_json(span: otel.Span, name: str, value: Any) -> None:
    span.set_attribute(OBSERVATION + name, json.dumps(value, ensure_ascii=False, default=str))


def fail(span: otel.Span, reason: str) -> None:
    """``reason`` is one of our own codes. The text of an exception may quote the request."""
    span.set_attribute(OBSERVATION + "level", "ERROR")
    span.set_attribute(OBSERVATION + "status_message", reason)


def start(
    trace: Trace | None,
    kind: str,
    name: str,
    *,
    parent: otel.Span | None = None,
    at: datetime | None = None,
) -> otel.Span:
    """Open a span under ``parent``, else under the open span of the same trace, else on top."""
    if trace is None or not enabled():
        return otel.INVALID_SPAN
    try:
        above = parent or otel.get_current_span()
        number = int(trace.trace_id, 16)
        same = above.get_span_context().trace_id == number
        context = otel.set_span_in_context(above if same else otel.INVALID_SPAN)
        root = _NEW_ROOT.set(number)
        try:
            return _tracer().start_span(
                name,
                context,
                attributes={**trace.attributes, OBSERVATION + "type": kind},
                start_time=_nanoseconds(at),
            )
        finally:
            _NEW_ROOT.reset(root)
    except Exception:
        logger.warning("span %s was not started", name, exc_info=True)
        return otel.INVALID_SPAN


def end(span: otel.Span, at: datetime | None = None) -> None:
    span.end(_nanoseconds(at))


@contextmanager
def observe(trace: Trace | None, kind: str, name: str) -> Iterator[otel.Span]:
    """The exception itself is never recorded. The caller names the failure if it needs one."""
    span = start(trace, kind, name)
    try:
        with otel.use_span(span, record_exception=False, set_status_on_exception=False):
            yield span
    finally:
        span.end()


def for_run(run_id: str | None) -> Trace | None:
    """The trace of a run, for code that knows only its number."""
    if run_id is None or not enabled():
        return None
    number = trace_id_of(run_id)
    current = CURRENT.get()
    if current is not None and current.trace_id == number:
        return current
    return Trace(number, {"langfuse.trace.metadata.moldy_run_id": run_id}, names=False)


def traceparent(span: otel.Span) -> str | None:
    """Sampled spans only: agentgateway writes the number to its log, and may add spans to it."""
    context = span.get_span_context()
    if not isinstance(span, Span) or not context.trace_flags.sampled:
        return None
    return f"00-{context.trace_id:032x}-{context.span_id:016x}-01"
