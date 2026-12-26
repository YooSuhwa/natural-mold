from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.exceptions import AppError
from app.models.execution_contract import (
    Allocation,
    Attempt,
    BudgetPeriod,
    Effect,
    Participant,
    Reservation,
)
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationTrial
from app.services.execution_contract.budget import Lifetime, Quote, money, reserve_bundle
from app.services.execution_contract.effects import Claim, Intent, plan_effect
from app.services.execution_contract.identity import ContractError, digest
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.tenancy.company_charges import accounting

from . import agent_schedule
from .agent_ledger import usage_for_run as usage_for_run
from .agent_materials import AgentMaterials
from .evaluation import same_json
from .evaluation_trials import trial_query

MAX_SECONDS = 3600


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class AgentBudget:
    context: SkillEvaluationContext
    started_at: datetime

    @property
    def organization(self) -> OrgContext:
        ctx = self.context.organization
        if not isinstance(ctx, OrgContext):
            raise ContractError("denied")
        return ctx

    @property
    def plan(self) -> dict:
        return self.context.config["quote"]

    def check_time(self, *, initial: bool = False) -> None:
        stamp = now()
        if initial and stamp >= datetime.fromisoformat(self.plan["expires"]):
            raise AppError("quote_expired", "견적이 만료됐어요. 새 견적을 확인해 주세요.", 409)
        timeout = self.plan["timeout"]
        if type(timeout) is not int or not 0 < timeout <= MAX_SECONDS:
            raise agent_schedule.changed()
        if stamp >= utc(self.started_at) + timedelta(seconds=timeout):
            raise AppError("run_timeout", "평가 실행 시간이 끝났어요.", 409)

    async def verify_run(self, db: AsyncSession, ctx: OrgContext, run: SkillEvaluationRun) -> None:
        from .agent_policy import require_enabled

        config = self.context.config
        if (
            self.organization != ctx
            or run.id != self.context.run_id
            or run.skill_id != self.context.skill_id
            or run.evaluation_set_id != self.context.evaluation_set_id
            or run.status != "running"
            or not run.started_at
            or utc(run.started_at) != utc(self.started_at)
            or not same_json(config, run.run_config)
            or any(
                config.get(key) is not True
                for key in ("paid_consent", "external_consent", "command_consent")
            )
        ):
            raise agent_schedule.changed()
        plan = self.plan
        schedule = agent_schedule.build(self.context.evals, plan["options"])
        if (
            plan["tenant"] != str(ctx.tenant_id)
            or plan["org"] != str(ctx.org_id)
            or plan["user"] != str(ctx.user_id)
            or plan["policy_revision"] != await require_enabled(db, ctx)
            or not same_json(plan["trials"], schedule.trials)
            or plan["slots"] != schedule.slots
            or plan["maximum"] != len(schedule.slots)
            or plan["calls"] != schedule.calls
            or set(plan["slot_routes"]) != {slot.partition("/")[0] for slot in schedule.slots}
            or plan["cost"] != config["budget"]
        ):
            raise agent_schedule.changed()
        self.check_time()

    def allocation(self, slot: str) -> tuple[Intent, Quote]:
        plan = self.plan
        if slot not in plan["slots"]:
            raise ContractError("unreserved")
        purpose = slot.partition("/")[0]
        route = plan["slot_routes"][purpose]
        options = plan["options"]
        role = options.get("runner_model_id") if purpose == "agent" else None
        if (
            route["purpose"] != purpose
            or route["role"] != (role or options["grader_model_id"])
            or money(Decimal(route["unit_usd"])) <= 0
        ):
            raise agent_schedule.changed()
        arguments = digest([plan["quote_id"], slot, route])
        return (
            Intent(slot, slot, "paid", arguments, plan["quote_id"], "none"),
            Quote(
                Decimal(route["unit_usd"]),
                route["price_version"],
                route["provider"],
                quote_id=uuid5(self.context.run_id, slot),
                expires=utc(self.started_at) + timedelta(seconds=MAX_SECONDS),
            ),
        )

    async def held_slot(
        self,
        db: AsyncSession,
        intent: Intent,
        quote: Quote,
        *,
        actor: Participant | None = None,
        granted: bool = False,
    ) -> tuple[Effect, Reservation]:
        ctx = self.organization
        query = (
            select(Effect, Reservation, SkillEvaluationRun.started_at)
            .select_from(Effect)
            .join(Reservation, Reservation.effect_id == Effect.effect_id)
            .join(
                Participant,
                (Participant.request_id == Effect.request_id)
                & (Participant.path_id == Effect.path_id),
            )
            .join(SkillEvaluationRun, SkillEvaluationRun.id == Participant.job_id)
            .where(
                SkillEvaluationRun.kind == "agent",
                SkillEvaluationRun.status == "running",
                SkillEvaluationRun.cancellation_requested_at.is_(None),
                private_skill_child_predicate(SkillEvaluationRun, ctx),
                Participant.job_id == self.context.run_id,
                Participant.run_source == "skill_evaluation",
                Participant.tenant_id == ctx.tenant_id,
                Participant.org_id == ctx.org_id,
                Participant.caller_user_id == ctx.user_id,
                Effect.tenant_id == ctx.tenant_id,
                Effect.org_id == ctx.org_id,
                Effect.slot_key == intent.slot,
                Effect.effect_kind == intent.kind,
                Effect.item_key == intent.item,
                Effect.call_id == intent.call_id,
                Effect.idempotency_class == intent.idempotency,
                Effect.args_digest == intent.arguments,
                Effect.plan_digest == intent.plan,
                Effect.state == ("dispatching" if granted else "planned"),
                Reservation.tenant_id == ctx.tenant_id,
                Reservation.org_id == ctx.org_id,
                Reservation.quote_id == quote.quote_id,
                Reservation.provider == quote.provider,
                Reservation.billing_kind == quote.billing,
                Reservation.rate_version == quote.rate_version,
                Reservation.max_amount == quote.maximum,
                Reservation.actual_amount.is_(None),
                Reservation.state == ("dispatching" if granted else "reserved"),
            )
            .execution_options(populate_existing=True)
        )
        if actor is not None:
            query = query.where(Participant.participant_id == actor.participant_id).with_for_update(
                of=(Effect, Reservation)
            )
        row = (await db.execute(query)).one_or_none()
        if not row:
            raise ContractError("unreserved")
        effect, hold, started = row
        if not started or utc(started) != utc(self.started_at):
            raise agent_schedule.changed()
        if not hold.expires_at or utc(hold.expires_at) != quote.expires:
            raise ContractError("unreserved")
        return effect, hold

    async def lock_slot(
        self,
        db: AsyncSession,
        actor: Participant,
        intent: Intent,
        quote: Quote,
        *,
        grant: Claim | None = None,
    ) -> Effect:
        if (intent, quote) != self.allocation(intent.slot):
            raise ContractError("stale")
        _, case, repeat, arm, _ = intent.slot.split("/")
        trial = await db.scalar(
            trial_query(self.organization, self.context.run_id)
            .where(
                SkillEvaluationTrial.case_index == int(case),
                SkillEvaluationTrial.repeat_index == int(repeat),
                SkillEvaluationTrial.arm == arm,
                SkillEvaluationTrial.status == "running",
                SkillEvaluationTrial.completed_at.is_(None),
            )
            .with_for_update()
        )
        if not trial:
            raise ContractError("stale")
        effect, hold = await self.held_slot(
            db, intent, quote, actor=actor, granted=grant is not None
        )
        if grant is not None:
            await _verify_attempt(db, actor, effect, grant)
        await _verify_funding(db, actor, hold)
        self.check_time()
        return effect


async def _verify_attempt(
    db: AsyncSession, actor: Participant, effect: Effect, grant: Claim
) -> None:
    if (
        not grant.send
        or grant.provider_ref != effect.provider_ref
        or not await db.scalar(
            select(Attempt.attempt_id).where(
                Attempt.attempt_id == grant.attempt_id,
                Attempt.tenant_id == actor.tenant_id,
                Attempt.org_id == actor.org_id,
                Attempt.request_id == actor.request_id,
                Attempt.path_id == actor.path_id,
                Attempt.participant_id == actor.participant_id,
                Attempt.effect_id == effect.effect_id,
                Attempt.attempt_no == 1,
                Attempt.ended_at.is_(None),
                Attempt.outcome.is_(None),
            )
        )
    ):
        raise ContractError("stale")


async def _verify_funding(db: AsyncSession, actor: Participant, hold: Reservation) -> None:
    member = f"{actor.org_id}/{actor.caller_user_id}"
    expected = {
        ("tenant", str(actor.tenant_id), "month"),
        ("org", str(actor.org_id), "month"),
        ("user", member, "month"),
        ("user", member, "week"),
    }
    async with accounting(db):
        periods = await db.execute(
            select(BudgetPeriod.axis, BudgetPeriod.subject_key, BudgetPeriod.period_kind)
            .join(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .where(
                Allocation.tenant_id == actor.tenant_id,
                Allocation.org_id == actor.org_id,
                Allocation.reservation_id == hold.reservation_id,
                Allocation.allocated == hold.max_amount,
                Allocation.released == 0,
            )
        )
        if set(periods.tuples()) != expected:
            raise ContractError("unreserved")
        if await db.scalar(
            select(Reservation.reservation_id)
            .join(Effect, Effect.effect_id == Reservation.effect_id)
            .where(
                Effect.request_id == actor.request_id,
                Reservation.actual_amount > Reservation.max_amount,
            )
            .limit(1)
        ):
            raise ContractError("provider_stopped")


async def reserve_run(
    db: AsyncSession, context: SkillEvaluationContext, *, started_at: datetime
) -> AgentMaterials:
    from app.services.execution_contract.evaluation import bind_evaluation

    from . import agent_plan

    budget = AgentBudget(context, started_at)
    try:
        materials = await agent_plan.revalidate(db, context, initial=True)
        actor = await bind_evaluation(
            db, budget.organization, context.run_id, agent=budget, initial=True
        )
        holds: list[tuple[Effect, Quote, tuple[Lifetime, ...]]] = []
        for slot in budget.plan["slots"]:
            intent, quote = budget.allocation(slot)
            holds.append((await plan_effect(db, actor, intent), quote, ()))
        if sum(quote.maximum for _, quote, _ in holds) != Decimal(budget.plan["cost"]):
            raise agent_schedule.changed()
        budget.check_time(initial=True)
        await reserve_bundle(db, holds)
        budget.check_time(initial=True)
        await db.commit()
        return materials
    except BaseException:
        await db.rollback()
        raise


async def claim_slot(
    db: AsyncSession, context: SkillEvaluationContext, slot: str, *, started_at: datetime
) -> Claim:
    from app.services.execution_contract.evaluation import claim_evaluation

    budget = AgentBudget(context, started_at)
    budget.check_time()
    intent, quote = budget.allocation(slot)
    ctx = budget.organization
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    await budget.held_slot(db, intent, quote)
    grant = await claim_evaluation(
        db, budget.organization, context.run_id, intent, quote, agent=budget
    )
    budget.check_time()
    return grant


async def verify_grant(
    db: AsyncSession,
    context: SkillEvaluationContext,
    slot: str,
    grant: Claim,
    *,
    started_at: datetime,
) -> None:
    from app.services.execution_contract.evaluation import bind_evaluation

    budget = AgentBudget(context, started_at)
    budget.check_time()
    actor = await bind_evaluation(db, budget.organization, context.run_id, agent=budget)
    await budget.lock_slot(db, actor, *budget.allocation(slot), grant=grant)
