"""One generation for a route call, and one plain span under it for each send.

Tokens and cost are only on the generation. Its cost is what the ledger booked, so the total in
Langfuse is the total of the ledger.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from opentelemetry.trace import INVALID_SPAN, Span

from app.config import settings
from app.observability.otlp import (
    CURRENT,
    OBSERVATION,
    UNTRACED,
    Trace,
    end,
    fail,
    set_json,
    set_values,
    start,
    trace_id_of,
    traceparent,
)

from .contracts import CallSpec, LogicalCall, Outcome, Route, Ticket, Usage


def trace_of(spec: CallSpec, logical: LogicalCall) -> Trace | None:
    if spec.purpose in UNTRACED:
        return None
    run = spec.run_id or spec.origin_run_id
    number = trace_id_of(str(run or logical.call_id))
    current = CURRENT.get()
    if current is not None and (run is None or current.trace_id == number):
        return current
    fields = {
        "langfuse.trace.name": f"llm.{spec.purpose}",
        "langfuse.environment": settings.app_env.lower(),
        "langfuse.user.id": spec.user_id,
        "langfuse.trace.metadata.moldy_tenant_id": spec.tenant_id,
        "langfuse.trace.metadata.moldy_org_id": spec.org_id,
        "langfuse.trace.metadata.moldy_agent_id": spec.agent_id,
        "langfuse.trace.metadata.moldy_run_id": run,
    }
    kept = {key: str(value) for key, value in fields.items() if value is not None}
    tags = ["moldy", f"purpose:{spec.purpose}", f"tenant:{spec.tenant_id}"]
    return Trace(number, {**kept, "langfuse.trace.tags": tags}, names=False)


def buckets(usage: Usage) -> dict[str, int]:
    """Langfuse adds every bucket up, so a cached token may be in one of them only."""
    cached = usage.cache_read + usage.cache_write
    counts = {
        "input": max(usage.tokens_in - cached, 0),
        "output": usage.tokens_out,
        "cache_read_input_tokens": usage.cache_read,
        "cache_creation_input_tokens": usage.cache_write,
    }
    return {name: count for name, count in counts.items() if count}


class CallSpans:
    """Spans of one ``RouteCall``. Every method is safe when the call is not traced."""

    def __init__(
        self, spec: CallSpec, route: Route, logical: LogicalCall, langchain_run: UUID | None
    ) -> None:
        self.route = route
        self.trace = trace_of(spec, logical)
        if langchain_run is not None and (current := CURRENT.get()) is not None:
            current.claimed.add(langchain_run)
        self.generation = start(self.trace, "generation", f"llm.{spec.purpose}")
        self.send: Span = INVALID_SPAN
        self.sends = 0
        self.sent_at: datetime | None = None
        self.first_token_at: datetime | None = None
        set_values(self.generation, purpose=spec.purpose, call_id=logical.call_id)

    def sending(self, ticket: Ticket) -> str | None:
        """Open the span of one send and return the header that carries its number."""
        self.sends += 1
        self.send = start(self.trace, "span", "llm.attempt", parent=self.generation)
        set_values(
            self.send,
            attempt_id=ticket.attempt_id,
            attempt_no=self.sends,
            transport=self.route.transport,
        )
        self.sent_at = datetime.now(UTC)
        return traceparent(self.send)

    def sent(self, outcome: Outcome) -> None:
        if self.sent_at is None:
            return
        failure = outcome.failure
        set_values(
            self.send,
            outcome=outcome.state,
            http_status=failure.status if failure else None,
            provider_request_id=failure.request_id if failure else None,
            first_token_ms=outcome.first_token_ms,
        )
        if failure is not None:
            fail(self.send, failure.kind.value)
        end(self.send)
        if outcome.first_token_ms is not None:
            self.first_token_at = self.sent_at + timedelta(milliseconds=outcome.first_token_ms)
        self.sent_at = None

    def finish(self, outcome: Outcome, booked: Decimal | None) -> None:
        """``booked`` is ``None`` when the ledger has not settled. Langfuse would then guess a
        cost from the tokens, so the tokens stay in the metadata.
        """
        span, usage = self.generation, outcome.usage
        named = self.trace is not None and (self.trace.names or not self.route.base_url)
        span.set_attribute(
            OBSERVATION + "model.name", self.route.model_name if named else "registered"
        )
        set_values(span, provider=self.route.provider, sends=self.sends, outcome=outcome.state)
        counts: dict[str, Any] = buckets(usage) if usage else {}
        if booked is not None:
            set_json(span, "usage_details", counts)
            set_json(span, "cost_details", {"total": float(booked)})
        else:
            set_values(span, settled=False, **{f"tokens_{key}": n for key, n in counts.items()})
        if self.first_token_at is not None:
            set_json(span, "completion_start_time", self.first_token_at.isoformat())
        if outcome.failure is not None:
            fail(span, outcome.failure.kind.value)
        end(span)
