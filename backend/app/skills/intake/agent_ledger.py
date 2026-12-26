from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.models.execution_contract import Attempt, ChargeLink, Effect, Participant, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent


async def usage_for_run(db: AsyncSession, ctx: OrgContext, run_id: UUID) -> list[dict]:
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    rows = await db.execute(
        select(
            Effect.slot_key,
            Attempt.attempt_id,
            Reservation.actual_amount,
            SpendEvent,
        )
        .select_from(Participant)
        .join(SkillEvaluationRun, SkillEvaluationRun.id == Participant.job_id)
        .join(Attempt, Attempt.participant_id == Participant.participant_id)
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .join(Reservation, Reservation.effect_id == Effect.effect_id)
        .outerjoin(
            ChargeLink,
            (ChargeLink.attempt_id == Attempt.attempt_id) & (ChargeLink.direction == 1),
        )
        .outerjoin(
            SpendEvent,
            (SpendEvent.tenant_id == ChargeLink.tenant_id)
            & (SpendEvent.event_id == ChargeLink.spend_event_id),
        )
        .where(
            SkillEvaluationRun.id == run_id,
            SkillEvaluationRun.kind == "agent",
            private_skill_child_predicate(SkillEvaluationRun, ctx),
            Participant.run_source == "skill_evaluation",
            Participant.caller_user_id == ctx.user_id,
            Participant.tenant_id == ctx.tenant_id,
            Participant.org_id == ctx.org_id,
            Effect.effect_kind == "paid",
            Reservation.state.in_(("dispatching", "unknown", "confirmed", "settled")),
        )
        .order_by(Attempt.started_at, Attempt.attempt_id)
        .execution_options(populate_existing=True)
    )
    events = []
    for slot, attempt_id, amount, spend in rows:
        event_id = uuid5(attempt_id, "model")
        incoming = outgoing = cost = None
        if spend and spend.event_id == event_id and isinstance(amount, Decimal):
            payload = spend.payload or {}
            incoming = spend.tokens_in if spend.settled_at else payload.get("tokens_in")
            outgoing = spend.tokens_out if spend.settled_at else payload.get("tokens_out")
            cost = format(amount, ".8f")
        events.append(
            {
                "slot": slot,
                "attempt_id": str(attempt_id),
                "event_id": str(event_id),
                "tokens_in": incoming,
                "tokens_out": outgoing,
                "cost_usd": cost,
            }
        )
    return events
