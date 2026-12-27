from __future__ import annotations

import re
from typing import TYPE_CHECKING
from uuid import uuid5

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.models.execution_contract import Attempt, ChargeLink, Effect, Participant, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.services.skill_evaluation_usage import ModelPricing

from .identity import ContractError, digest

if TYPE_CHECKING:
    from .settlement import Evidence, Line


def _matches_amount(line: Line, evidence: Evidence, route: dict, slot: str) -> bool:
    call = line.model
    if (
        not call
        or call.event_id != line.event_id
        or call.usage_date != line.occurred_on
        or call.cost_usd != float(line.amount)
        or any(
            type(n) is not int or not 0 <= n <= 2147483647
            for n in (call.tokens_in, call.tokens_out)
        )
    ):
        return False
    if route["provider"] == "openai_compatible":
        return (
            line.tokens_cached is None
            and line.source is not None
            and evidence.reference == line.source
            and re.fullmatch("[0-9a-f]{64}", line.source) is not None
        )
    price = ModelPricing.from_route(route)
    return (
        line.source is None
        and evidence.reference == slot
        and (line.tokens_cached is None or route["provider"] == "openai")
        and price.cost_for(call.tokens_in, call.tokens_out, tokens_cached=line.tokens_cached)
        == line.amount
    )


async def _matches_original(
    db: AsyncSession, attempt: Attempt, hold: Reservation, line: Line
) -> bool:
    source = line.source_key(hold.provider)
    prior = (
        await db.scalars(
            select(ChargeLink).where(
                ChargeLink.tenant_id == hold.tenant_id,
                or_(
                    ChargeLink.source_key == source,
                    ChargeLink.event_id == line.event_id,
                    (ChargeLink.attempt_id == attempt.attempt_id) & (ChargeLink.direction == 1),
                ),
            )
        )
    ).all()
    spent = await db.get(
        SpendEvent, (hold.tenant_id, line.event_id), populate_existing=True, with_for_update=True
    )
    if not prior:
        return spent is None
    if len(prior) != 1 or not spent or not line.model:
        return False
    original = prior[0]
    payload = spent.payload or {}
    incoming = spent.tokens_in if spent.settled_at else payload.get("tokens_in")
    outgoing = spent.tokens_out if spent.settled_at else payload.get("tokens_out")
    return (
        original.attempt_id == attempt.attempt_id
        and original.reservation_id == hold.reservation_id
        and original.source_key == source
        and original.event_id == line.event_id
        and original.occurred_on == line.occurred_on
        and original.amount == line.amount
        and (incoming, outgoing) == (line.model.tokens_in, line.model.tokens_out)
        and attempt.tokens_cached == line.tokens_cached
    )


async def matches_receipt(
    db: AsyncSession,
    attempt: Attempt,
    effect: Effect,
    hold: Reservation,
    evidence: Evidence,
    lines: tuple[Line, ...],
) -> bool:
    actor = await db.get(Participant, attempt.participant_id)
    if not actor or actor.run_source != "skill_evaluation":
        return True
    if not actor.org_id or not actor.job_id or not actor.caller_user_id:
        raise ContractError("scope_mismatch")
    ctx = OrgContext(actor.org_id, actor.tenant_id, actor.caller_user_id)
    purpose = effect.slot_key.partition("/")[0]
    quote = SkillEvaluationRun.run_config["quote"]
    result = (
        await db.execute(
            select(
                SkillEvaluationRun.kind,
                quote["quote_id"].as_string(),
                quote["slot_routes"][purpose],
                quote["direct_rates"],
            ).where(
                SkillEvaluationRun.id == actor.job_id,
                private_skill_child_predicate(SkillEvaluationRun, ctx),
            )
        )
    ).one_or_none()
    if not result:
        raise ContractError("scope_mismatch")
    kind, plan_id, route, direct_rates = result
    if kind != "agent":
        if direct_rates is None:
            return all(line.tokens_cached is None for line in lines)
        if not isinstance(direct_rates, dict) or direct_rates.get("provider") != "openai":
            return False
        route = direct_rates
    if len(lines) != 1:
        return False
    line = lines[0]
    if line.correction_of:
        return True
    return (
        isinstance(route, dict)
        and (kind != "agent" or route.get("purpose") == purpose)
        and hold.provider == route.get("provider")
        and hold.rate_version == route.get("price_version")
        and hold.quote_id == uuid5(actor.job_id, effect.slot_key)
        and effect.plan_digest == plan_id
        and effect.args_digest == digest([plan_id, effect.slot_key, route])
        and line.account == "default"
        and line.line_key == "single"
        and line.event_id == uuid5(attempt.attempt_id, "model")
        and _matches_amount(line, evidence, route, effect.slot_key)
        and await _matches_original(db, attempt, hold, line)
    )
