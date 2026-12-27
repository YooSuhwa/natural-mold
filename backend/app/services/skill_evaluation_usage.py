"""Measured LLM usage capture for skill evaluation runs (Phase 3 spec §5.1).

The evaluator threads one :class:`LlmUsageCollector` through every model call
(arms + grader); the worker converts the collected totals into the persisted
``run.usage`` rollup and a ``skill_usage_events`` ledger row.

Cost stays ``None`` when the runner model has no pricing — "unknown" must not
collapse into "free" (spec §3.1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model
from app.schemas.skill_builder import JsonValue


@dataclass(frozen=True, slots=True)
class ModelPricing:
    cost_per_input_token: Decimal | None
    cost_per_output_token: Decimal | None
    cost_per_cache_read_token: Decimal | None = None

    @property
    def available(self) -> bool:
        return self.cost_per_input_token is not None and self.cost_per_output_token is not None

    @classmethod
    def from_route(cls, route: dict) -> ModelPricing:
        cache_read = route.get("cost_per_cache_read_token")
        return cls(
            Decimal(route["cost_per_input_token"]),
            Decimal(route["cost_per_output_token"]),
            None if cache_read is None else Decimal(cache_read),
        )

    def maximum(self, tokens_in: int, tokens_out: int) -> Decimal | None:
        cached = self.cost_per_cache_read_token
        if cached is not None and (
            not cached.is_finite()
            or not 0 <= cached < Decimal("10000")
            or cached.quantize(Decimal("1e-8")) != cached
        ):
            return None
        high = (
            cached is not None
            and self.cost_per_input_token is not None
            and cached > self.cost_per_input_token
        )
        return self.cost_for(tokens_in, tokens_out, tokens_cached=tokens_in if high else 0)

    def cost_for(
        self, tokens_in: int, tokens_out: int, *, tokens_cached: int | None = None
    ) -> Decimal | None:
        ordinary = self.cost_per_input_token
        output = self.cost_per_output_token
        cached = self.cost_per_cache_read_token
        if ordinary is None or output is None:
            return None
        if tokens_cached is None and cached is None:
            tokens_cached = 0
        if type(tokens_cached) is not int or not 0 <= tokens_cached <= tokens_in:
            return None
        read = ordinary if cached is None else cached
        return (
            ordinary * (tokens_in - tokens_cached) + read * tokens_cached + output * tokens_out
        ).quantize(Decimal("0.00000001"))


UNPRICED = ModelPricing(cost_per_input_token=None, cost_per_output_token=None)


async def resolve_model_pricing(db: AsyncSession, model_name: str | None) -> ModelPricing:
    """Look up per-token pricing for a runner model name.

    Multiple providers may register the same ``model_name`` — prefer a row
    that actually carries pricing so a priced catalog entry is not shadowed
    by an unpriced manual one.
    """

    if not model_name:
        return UNPRICED
    rows = (
        await db.execute(
            select(Model.cost_per_input_token, Model.cost_per_output_token).where(
                Model.model_name == model_name,
                Model.tenant_id.is_(None),
            )
        )
    ).all()
    for cost_in, cost_out in rows:
        if cost_in is not None and cost_out is not None:
            return ModelPricing(cost_per_input_token=cost_in, cost_per_output_token=cost_out)
    if rows:
        cost_in, cost_out = rows[0]
        return ModelPricing(cost_per_input_token=cost_in, cost_per_output_token=cost_out)
    return UNPRICED


@dataclass(slots=True)
class LlmUsageCollector:
    """Accumulates ``usage_metadata`` across the evaluator's model calls."""

    model_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    measurements: list[tuple[int, int, ModelPricing | None]] = field(default_factory=list)
    billed_costs: dict[int, Decimal] = field(default_factory=dict)
    missing: list[JsonValue] = field(default_factory=list)

    def add_response(
        self,
        message: Any,
        *,
        pricing: ModelPricing | None = None,
        billed_usd: Decimal | None = None,
    ) -> tuple[int, int]:
        """Only a complete pair of explicit nonnegative integer counters is measured."""
        self.model_calls += 1
        usage = getattr(message, "usage_metadata", None)
        if isinstance(usage, dict):
            incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
            if type(incoming) is int and type(outgoing) is int and min(incoming, outgoing) >= 0:
                if billed_usd is not None:
                    self.billed_costs[len(self.measurements)] = billed_usd
                self.measurements.append((incoming, outgoing, pricing))
                self.tokens_in += incoming
                self.tokens_out += outgoing
                return incoming, outgoing
        self.missing.append(
            {"call": self.model_calls, "reason": "invalid_counts" if usage else "missing_usage"}
        )
        return 0, 0

    def rollup(self, pricing: ModelPricing) -> dict[str, JsonValue]:
        measured = len(self.measurements)
        state = "complete" if self.model_calls else "not_called"
        if self.missing:
            state = "partial" if measured else "unknown"
        costs = [
            self.billed_costs[n] if n in self.billed_costs else (rate or pricing).cost_for(i, o)
            for n, (i, o, rate) in enumerate(self.measurements)
        ]
        known = sum((amount for amount in costs if amount is not None), Decimal(0))
        total = None if self.missing or None in costs else known
        return {
            "measured": True,
            "tokens_measured": not self.missing,
            "measurement_state": state,
            "model_calls": self.model_calls,
            "measured_calls": measured,
            "missing_calls": len(self.missing),
            "missing_reasons": list(self.missing),
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "known_cost_usd": float(known),
            "cost_usd": float(total) if total is not None else None,
            "exact_cost_usd": format(total, ".8f") if total is not None else None,
        }
