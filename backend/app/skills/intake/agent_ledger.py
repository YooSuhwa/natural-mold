from collections import defaultdict
from collections.abc import Collection
from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.models.execution_contract import Attempt, ChargeLink, Effect, Participant, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.spend_event import SpendEvent
from app.schemas.skill_evaluation_result import JsonObject

from .agent_summary import usage_for_trials
from .evaluation_trials import TERMINAL, kind_matches, owned_runs, trial_query


async def usage_for_run(
    db: AsyncSession, ctx: OrgContext, run_id: UUID, *, include_unsent: bool = False
) -> list[dict]:
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    events = await _events(db, ctx, [run_id], include_unsent=include_unsent)
    return events.get(run_id, [])


async def _events(
    db: AsyncSession,
    ctx: OrgContext,
    ids: Collection[UUID],
    *,
    include_unsent: bool,
    measured_runs: Collection[UUID] = (),
) -> dict[UUID, list[dict]]:
    if not ids:
        return {}
    counted = Reservation.state.in_(("dispatching", "unknown", "confirmed", "settled"))
    if include_unsent:
        counted = counted | (
            (Reservation.state == "released")
            & Reservation.reconciliation_ref.is_not(None)
            & (Effect.state == "canceled")
        )
    if measured_runs:
        adjusted = (
            select(Participant.participant_id)
            .join(Attempt, Attempt.participant_id == Participant.participant_id)
            .join(ChargeLink, ChargeLink.attempt_id == Attempt.attempt_id)
            .where(
                Participant.job_id.in_(measured_runs),
                Participant.caller_user_id == ctx.user_id,
                ChargeLink.tenant_id == ctx.tenant_id,
                ChargeLink.org_id == ctx.org_id,
                ChargeLink.state == "posted",
                ChargeLink.direction == -1,
            )
        )
        counted &= SkillEvaluationRun.id.not_in(measured_runs) | Participant.participant_id.in_(
            adjusted
        )
    rows = await db.execute(
        select(
            SkillEvaluationRun.id,
            Effect.slot_key,
            Attempt.attempt_id,
            Reservation.state,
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
            (ChargeLink.attempt_id == Attempt.attempt_id)
            & (ChargeLink.reservation_id == Reservation.reservation_id)
            & (ChargeLink.tenant_id == ctx.tenant_id)
            & (ChargeLink.org_id == ctx.org_id)
            & (ChargeLink.state == "posted")
            & (ChargeLink.direction == 1),
        )
        .outerjoin(
            SpendEvent,
            (SpendEvent.tenant_id == ChargeLink.tenant_id)
            & (SpendEvent.event_id == ChargeLink.spend_event_id),
        )
        .where(
            SkillEvaluationRun.id.in_(ids),
            SkillEvaluationRun.kind == "agent",
            SkillEvaluationRun.id.in_(owned_runs(ctx)),
            Participant.run_source == "skill_evaluation",
            Participant.caller_user_id == ctx.user_id,
            Participant.tenant_id == ctx.tenant_id,
            Participant.org_id == ctx.org_id,
            Effect.effect_kind == "paid",
            counted,
        )
        .order_by(Attempt.started_at, Attempt.attempt_id)
        .execution_options(populate_existing=True)
    )
    events: dict[UUID, list[dict]] = defaultdict(list)
    for run_id, slot, attempt_id, state, amount, spend in rows:
        event_id = uuid5(attempt_id, "model")
        incoming = outgoing = cost = None
        if (
            state in ("confirmed", "settled")
            and isinstance(amount, Decimal)
            and spend
            and spend.event_id == event_id
            and _owned_spend(spend, ctx)
        ):
            payload = spend.payload or {}
            incoming = spend.tokens_in if spend.settled_at else payload.get("tokens_in")
            outgoing = spend.tokens_out if spend.settled_at else payload.get("tokens_out")
            cost = format(amount, ".8f")
        events[run_id].append(
            {
                "slot": slot,
                "attempt_id": str(attempt_id),
                "event_id": str(event_id),
                "tokens_in": incoming,
                "tokens_out": outgoing,
                "cost_usd": cost,
                **({"unsent": True} if state == "released" else {}),
            }
        )
    return events


def _owned_spend(spend: SpendEvent, ctx: OrgContext) -> bool:
    if spend.settled_at:
        return spend.user_id == ctx.user_id and spend.org_id == ctx.org_id
    payload = spend.payload or {}
    return payload.get("user_id") == str(ctx.user_id) and payload.get("org_id") == str(ctx.org_id)


def _finished(run: SkillEvaluationRun) -> bool:
    return run.kind == "agent" and run.status in TERMINAL and kind_matches(run)


async def trial_usage(
    db: AsyncSession, ctx: OrgContext, run: SkillEvaluationRun, trials: Collection[Trial]
) -> dict[UUID, JsonObject]:
    if not trials or not _finished(run):
        return {}
    measured = all(
        None not in (trial.model_calls, trial.tokens_in, trial.tokens_out, trial.cost_usd)
        for trial in trials
    )
    events = await _events(
        db, ctx, [run.id], include_unsent=True, measured_runs=[run.id] if measured else ()
    )
    if not events:
        return {}
    return {trial.id: usage_for_trials([trial], events[run.id]) for trial in trials}


async def history_usage(
    db: AsyncSession, ctx: OrgContext, runs: Collection[SkillEvaluationRun]
) -> dict[UUID, JsonObject]:
    states = {run.id: (run.usage or {}).get("measurement_state") for run in runs if _finished(run)}
    events = await _events(
        db,
        ctx,
        [key for key, state in states.items() if state != "not_called"],
        include_unsent=True,
        measured_runs=[key for key, state in states.items() if state == "complete"],
    )
    if not events:
        return {}
    trials = await db.scalars(
        trial_query(ctx, None)
        .where(Trial.run_id.in_(events))
        .options(
            load_only(
                Trial.run_id,
                Trial.case_index,
                Trial.repeat_index,
                Trial.arm,
                Trial.model_calls,
                Trial.tokens_in,
                Trial.tokens_out,
                Trial.cost_usd,
                raiseload=True,
            )
        )
    )
    grouped: dict[UUID, list[Trial]] = defaultdict(list)
    for trial in trials:
        grouped[trial.run_id].append(trial)
    return {key: usage_for_trials(rows, events[key]) for key, rows in grouped.items()}
