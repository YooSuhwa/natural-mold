from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, DecimalException
from uuid import UUID, uuid5

from app.hooks.base import ModelCharge
from app.services.execution_contract.budget import money
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line
from app.services.skill_evaluation_usage import ModelPricing

from .agent_transport import PaidReply, PreparedCall
from .evaluation_send import unsent


def verified_reply(reply: PaidReply, prepared: PreparedCall, *, elapsed_ms: int = 0) -> PaidReply:
    if type(reply.duration_ms) is not int or not 0 <= reply.duration_ms <= 2147483647:
        reply = replace(reply, duration_ms=elapsed_ms)
    if reply.reason_code not in (
        None,
        "invalid_tool_call",
        "provider_unknown",
        "provider_blocked",
        "provider_over_limit",
    ):
        reply = replace(reply, message=None, reason_code="provider_unknown")
    route = prepared.route
    usage = reply.usage_metadata
    incoming = usage.get("input_tokens") if isinstance(usage, dict) else None
    outgoing = usage.get("output_tokens") if isinstance(usage, dict) else None
    blocked = reply.reason_code in ("provider_over_limit", "provider_blocked")
    unknown = PaidReply(
        duration_ms=reply.duration_ms,
        reason_code=reply.reason_code if blocked else "provider_unknown",
    )
    if (
        type(incoming) is not int
        or type(outgoing) is not int
        or min(incoming, outgoing) < 0
        or max(incoming, outgoing) > 2147483647
    ):
        return unknown
    counts = {"input_tokens": incoming, "output_tokens": outgoing}
    unknown = replace(unknown, usage_metadata=counts)
    amount = reply.cost_usd
    if not isinstance(amount, Decimal):
        return unknown
    try:
        money(amount)
        if route["provider"] == "openai_compatible":
            if (
                reply.tokens_cached is not None
                or not isinstance(reply.receipt_ref, str)
                or not re.fullmatch(r"[0-9a-f]{64}", reply.receipt_ref)
            ):
                return unknown
        else:
            price = ModelPricing.from_route(route)
            if (
                reply.receipt_ref is not None
                or (reply.tokens_cached is not None and route["provider"] != "openai")
                or price.cost_for(incoming, outgoing, tokens_cached=reply.tokens_cached) != amount
            ):
                return unknown
    except (ContractError, DecimalException):
        return unknown
    reason = reply.reason_code
    if (
        amount > Decimal(route["unit_usd"])
        or incoming > prepared.input_limit
        or outgoing > prepared.output_limit
    ):
        reason = "provider_over_limit"
    return replace(reply, reason_code=reason, usage_metadata=counts)


def charge(
    slot: str, attempt_id: UUID, reply: PaidReply, stamp: datetime
) -> tuple[dict, Evidence, tuple[Line, ...]]:
    counts = reply.usage_metadata or {}
    incoming, outgoing = counts.get("input_tokens", 0), counts.get("output_tokens", 0)
    amount = reply.cost_usd
    event_id = uuid5(attempt_id, "model")
    event = {
        "slot": slot,
        "at": stamp.isoformat(),
        "attempt_id": str(attempt_id),
        "event_id": str(event_id),
        "tokens_in": incoming if reply.usage_metadata is not None else None,
        "tokens_out": outgoing if reply.usage_metadata is not None else None,
        "tokens_measured": reply.usage_metadata is not None,
        "duration_ms": reply.duration_ms,
        "cost_usd": format(amount, ".8f") if amount is not None else None,
    }
    if reply.not_sent is not None:
        return event, unsent(slot, reply.not_sent), ()
    if amount is None:
        return event, Evidence("unknown", slot), ()
    model = ModelCharge(event_id, incoming, outgoing, float(amount), None, stamp.date())
    line = Line(
        event_id,
        amount,
        stamp.date(),
        source=reply.receipt_ref,
        model=model,
        tokens_cached=reply.tokens_cached,
    )
    return event, Evidence("charged", reply.receipt_ref or slot), (line,)


def measurements(events: list[dict]) -> dict:
    known = all(row["tokens_measured"] for row in events)
    costs = [Decimal(row["cost_usd"]) for row in events if row["cost_usd"] is not None]
    return {
        "model_calls": len(events),
        "tokens_in": sum(row["tokens_in"] for row in events) if known else None,
        "tokens_out": sum(row["tokens_out"] for row in events) if known else None,
        "cost_usd": sum(costs, Decimal(0)) if len(costs) == len(events) else None,
    }
