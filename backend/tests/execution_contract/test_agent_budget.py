from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.execution_contract import (
    Allocation,
    Attempt,
    Effect,
    ExecutionRequest,
    Reservation,
)
from app.models.organization import Organization, OrganizationMember, Tenant
from app.models.skill_evaluation import SkillEvaluationSet
from app.services.execution_contract import budget
from app.services.execution_contract.evaluation import claim_evaluation
from app.services.execution_contract.identity import ContractError, digest
from app.services.skill_evaluation_worker_state import build_context
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills import intake
from app.skills.intake import agent_budget, agent_schedule
from app.skills.intake.evaluation_trials import add_trial
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]

FIRST = "agent/1/0/with_skill/0"
SECOND = "agent/1/0/with_skill/1"
GRADE = "grade/1/0/with_skill/0"


@dataclass
class Scenario:
    context: SkillEvaluationContext
    start: datetime
    at: datetime

    @property
    def plan(self):
        return self.context.config["quote"]

    async def reserve(self, db, *, start_trial=True):
        await agent_budget.reserve_run(db, self.context, started_at=self.start)
        if start_trial:
            assert isinstance(self.context.organization, OrgContext)
            trial = await add_trial(
                db,
                self.context.organization,
                self.context.run_id,
                case_index=1,
                repeat_index=0,
                arm="with_skill",
            )
            assert trial
            await db.commit()

    async def claim(self, db, slot=FIRST):
        return await agent_budget.claim_slot(db, self.context, slot, started_at=self.start)

    async def verify(self, db, slot, grant):
        await agent_budget.verify_grant(db, self.context, slot, grant, started_at=self.start)


def route(purpose, provider, role, unit):
    return {
        "purpose": purpose,
        "role": role,
        "provider": provider,
        "base_url": "https://gateway.invalid/v1"
        if provider == "openai_compatible"
        else "https://api.openai.com/v1",
        "transport": "direct",
        "model_name": f"synthetic-{purpose}",
        "connection_revision": 1,
        "cost_per_input_token": "0.00000300",
        "cost_per_output_token": "0.00001500",
        "unit_usd": unit,
        "price_version": digest([purpose, unit]),
    }


@pytest.fixture
async def scenario(db, job, monkeypatch):
    ctx, run = job
    base = await build_context(db, run)
    cases = await db.get_one(SkillEvaluationSet, base.evaluation_set_id)
    cases.evals = [{"input": "선택하지 않은 사례"}, {"input": "과제", "expected": "목표"}]
    start = datetime.now(UTC)
    options = {
        "case_indexes": [1],
        "repeats": 1,
        "baseline_comparison": False,
        "grader_model_id": "text_primary",
        "runner_model_id": "text_fallback",
    }
    schedule = agent_schedule.build(cases.evals, options)
    plan = {
        "kind": "agent",
        "tenant": str(ctx.tenant_id),
        "org": str(ctx.org_id),
        "user": str(ctx.user_id),
        "options": options,
        "policy_revision": 0,
        "expires": (start + timedelta(minutes=15)).isoformat(),
        "timeout": 3600,
        "slots": schedule.slots,
        "trials": schedule.trials,
        "maximum": 12,
        "calls": 11,
        "cost": "1.90000000",
        "slot_routes": {
            "agent": route("agent", "openai", "text_fallback", "0.18000000"),
            "grade": route("grade", "openai_compatible", "text_primary", "0.05000000"),
        },
    }
    plan["quote_id"] = digest(plan)
    run.started_at = start.replace(tzinfo=None)
    run.kind = "agent"
    run.run_config = {
        "v": 2,
        "quote": plan,
        "paid_consent": True,
        "command_consent": True,
        "external_consent": True,
        "budget": plan["cost"],
        "consented_at": start.isoformat(),
    }
    context = replace(base, evals=cases.evals, config=run.run_config)
    sample = Scenario(context, start, start)

    async def revalidate(_db, actual, *, initial):
        assert initial and actual is context
        return SimpleNamespace()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return sample.at.astimezone(tz)

    monkeypatch.setattr(intake, "agent_plan", SimpleNamespace(revalidate=revalidate), raising=False)
    monkeypatch.setattr(agent_budget, "now", lambda: sample.at)
    monkeypatch.setattr(budget, "datetime", Clock)
    await db.commit()
    return sample


async def assert_no_reservation(db):
    for table in (ExecutionRequest, Effect, Reservation, Attempt, Allocation):
        assert await db.scalar(select(table)) is None, table.__tablename__


@pytest.mark.parametrize("phase", ["before_bundle", "before_commit"])
async def test_reservation_expires_atomically_at_both_boundaries(db, scenario, monkeypatch, phase):
    target = "plan_effect" if phase == "before_bundle" else "reserve_bundle"
    original = getattr(agent_budget, target)

    async def expire(*args, **kwargs):
        result = await original(*args, **kwargs)
        if phase == "before_commit" or args[2].slot == scenario.plan["slots"][-1]:
            scenario.at = scenario.start + timedelta(minutes=15)
        return result

    if phase == "before_bundle":
        reserve_bundle = agent_budget.reserve_bundle

        async def require_unexpired(*args):
            assert scenario.at < datetime.fromisoformat(scenario.plan["expires"])
            return await reserve_bundle(*args)

        monkeypatch.setattr(agent_budget, "reserve_bundle", require_unexpired)
    monkeypatch.setattr(agent_budget, target, expire)
    with pytest.raises(AppError) as expired:
        await scenario.reserve(db)
    assert expired.value.code == "quote_expired"
    assert not db.in_transaction()
    await assert_no_reservation(db)


@pytest.mark.parametrize("owner", ["user", "org", "tenant"])
async def test_bundle_exceeding_any_limit_leaves_no_partial_holds(db, scenario, owner):
    ctx = scenario.context.organization
    if owner == "user":
        member = await db.get_one(OrganizationMember, (ctx.org_id, ctx.user_id))
        member.monthly_spend_limit = Decimal("1.50")
    elif owner == "org":
        org = await db.get_one(Organization, ctx.org_id)
        org.monthly_spend_limit = Decimal("1.50")
    else:
        tenant = await db.get_one(Tenant, ctx.tenant_id)
        tenant.limits = {**tenant.limits, "monthly_spend_limit": 1.5}
    await db.commit()
    with pytest.raises(ContractError, match="budget_exceeded"):
        await scenario.reserve(db)
    await assert_no_reservation(db)


async def test_original_quote_is_unchanged_and_reserved_slots_use_the_full_hour(db, scenario):
    await scenario.reserve(db)
    assert scenario.plan["expires"] == (scenario.start + timedelta(minutes=15)).isoformat()
    rows = (
        await db.execute(
            select(Effect.slot_key, Reservation).join(
                Reservation, Reservation.effect_id == Effect.effect_id
            )
        )
    ).all()
    assert {key for key, _ in rows} == {
        *(f"agent/1/0/with_skill/{i}" for i in range(10)),
        "grade/1/0/with_skill/0",
        "grade/1/0/with_skill/1",
    }
    for key, hold in rows:
        route = scenario.plan["slot_routes"][key.partition("/")[0]]
        assert hold.quote_id == uuid5(scenario.context.run_id, key)
        assert hold.expires_at.replace(tzinfo=UTC) == scenario.start + timedelta(hours=1)
        assert hold.max_amount == Decimal(route["unit_usd"])
        assert hold.provider == route["provider"] and hold.rate_version == route["price_version"]
    await db.commit()
    for slot, seconds in ((FIRST, 960), (SECOND, 3599)):
        scenario.at = scenario.start + timedelta(seconds=seconds)
        grant = await scenario.claim(db, slot)
        assert grant.send
        await db.commit()
        await scenario.verify(db, slot, grant)
        await db.commit()
    scenario.at = scenario.start + timedelta(hours=1)
    with pytest.raises(AppError) as expired:
        await scenario.claim(db, GRADE)
    assert expired.value.code == "run_timeout"
    assert (
        await db.scalar(
            select(Reservation.state).where(
                Reservation.quote_id == uuid5(scenario.context.run_id, GRADE)
            )
        )
        == "reserved"
    )


@pytest.mark.parametrize(
    "slot",
    [
        "agent/0/0/with_skill/0",
        "agent/1/0/with_skill/10",
        "grade/1/0/with_skill/2",
        "agent/1/0/without_skill/0",
        "agent/1/1/with_skill/0",
    ],
)
async def test_unknown_slots_cannot_create_a_plan_or_reservation(db, scenario, slot):
    await scenario.reserve(db)
    ctx = scenario.context
    budget = agent_budget.AgentBudget(ctx, scenario.start)
    intent, quote = budget.allocation(FIRST)
    with pytest.raises(ContractError, match="unreserved"):
        await scenario.claim(db, slot)
    with pytest.raises(ContractError, match="unreserved"):
        await claim_evaluation(
            db,
            ctx.organization,
            ctx.run_id,
            replace(intent, slot=slot, call_id=slot),
            replace(quote, quote_id=uuid5(ctx.run_id, slot)),
        )
    assert await db.scalar(select(Effect).where(Effect.slot_key == slot)) is None
    assert (
        await db.scalar(select(Reservation).where(Reservation.quote_id == uuid5(ctx.run_id, slot)))
        is None
    )
    assert await db.scalar(select(Attempt)) is None


async def test_unreserved_agent_is_not_enrolled_by_a_claim(db, scenario):
    with pytest.raises(ContractError, match="unreserved"):
        await scenario.claim(db)
    await assert_no_reservation(db)


async def test_planned_slot_requires_a_running_trial(db, scenario):
    await scenario.reserve(db, start_trial=False)
    with pytest.raises(ContractError, match="stale"):
        await scenario.claim(db)
    assert await db.scalar(select(Attempt)) is None


@pytest.mark.parametrize(
    "changed",
    [
        "rate_version",
        "quote_id",
        "max_amount",
        "provider",
        "expires_at",
        "allocation",
        "args_digest",
        "plan_digest",
        "call_id",
        "reservation",
    ],
)
async def test_mismatched_ledger_is_not_repaired_by_claiming_a_slot(db, scenario, changed):
    await scenario.reserve(db)
    effect = (await db.scalars(select(Effect).filter_by(slot_key=FIRST))).one()
    hold = (await db.scalars(select(Reservation).filter_by(effect_id=effect.effect_id))).one()
    values = {
        "rate_version": digest(["new rate"]),
        "quote_id": uuid4(),
        "max_amount": Decimal("0.19"),
        "provider": "another",
        "expires_at": scenario.start + timedelta(hours=2),
        "args_digest": digest(["different route"]),
        "plan_digest": digest(["another quote"]),
        "call_id": SECOND,
    }
    if changed in ("reservation", "allocation"):
        for allocation in await db.scalars(
            select(Allocation).filter_by(reservation_id=hold.reservation_id)
        ):
            await db.delete(allocation)
        await db.flush()
        if changed == "reservation":
            await db.delete(hold)
    else:
        setattr(
            effect if changed in ("args_digest", "plan_digest", "call_id") else hold,
            changed,
            values[changed],
        )
    await db.commit()
    with pytest.raises(ContractError, match="unreserved"):
        await scenario.claim(db)
    assert await db.scalar(select(Attempt)) is None
    if changed == "reservation":
        assert await db.scalar(select(Reservation).filter_by(effect_id=effect.effect_id)) is None


async def test_grant_is_one_use_and_tied_to_the_original_attempt(db, scenario):
    await scenario.reserve(db)
    first = await scenario.claim(db)
    await db.commit()
    await scenario.verify(db, FIRST, first)
    await db.commit()
    for other in (replace(first, send=False), replace(first, attempt_id=uuid4())):
        with pytest.raises(ContractError, match="stale"):
            await scenario.verify(db, FIRST, other)
        await db.rollback()
    with pytest.raises(ContractError, match="unreserved"):
        await scenario.claim(db)
    await db.rollback()
    second = await scenario.claim(db, SECOND)
    await db.commit()
    with pytest.raises(ContractError, match="stale"):
        await scenario.verify(db, SECOND, first)
    await db.rollback()
    await scenario.verify(db, SECOND, second)
    assert second.attempt_id != first.attempt_id


@pytest.mark.parametrize("mutation", ["started", "policy", "disabled", "revoked", "budget"])
async def test_after_initial_quote_expiry_all_other_pins_are_still_enforced(db, scenario, mutation):
    await scenario.reserve(db)
    scenario.at = scenario.start + timedelta(minutes=16)
    if mutation in ("policy", "disabled"):
        ctx = scenario.context.organization
        tenant = await db.get_one(Tenant, ctx.tenant_id)
        tenant.settings = {
            **tenant.settings,
            "skill_agent_evaluation": {"enabled": mutation != "disabled", "revision": 1},
        }
    elif mutation == "started":
        scenario.start += timedelta(seconds=1)
    elif mutation == "revoked":
        scenario.context = replace(
            scenario.context, config={**scenario.context.config, "command_consent": False}
        )
    else:
        scenario.context = replace(
            scenario.context, config={**scenario.context.config, "budget": "0.00000000"}
        )
    await db.commit()
    with pytest.raises(AppError) as refused:
        await scenario.claim(db)
    assert refused.value.code == (
        "agent_evaluation_disabled" if mutation == "disabled" else "evaluation_changed"
    )
    assert await db.scalar(select(Attempt)) is None


async def test_a_second_reservation_cannot_restart_a_bound_run(db, scenario):
    await scenario.reserve(db)
    with pytest.raises(ContractError, match="stale"):
        await scenario.reserve(db)
    assert await db.scalar(select(Attempt)) is None
    assert (await scenario.claim(db)).send
