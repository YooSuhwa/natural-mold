from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid5

import pytest
from sqlalchemy import select

from app.models.execution_contract import Attempt, Reservation
from app.models.organization import OrganizationMember
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.execution_contract import evaluation
from app.services.execution_contract.identity import ContractError, digest
from app.skills.intake import paid
from tests.execution_contract.test_agent_budget import FIRST
from tests.execution_contract.test_agent_budget import scenario as scenario
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


async def test_at_sixteen_minutes_a_valid_reservation_still_authorizes_a_send(db, scenario):
    await scenario.reserve(db)
    scenario.at = scenario.start + timedelta(minutes=16)
    grant = await scenario.claim(db, FIRST)
    assert grant.send
    await db.commit()
    await scenario.verify(db, FIRST, grant)
    assert (await db.get_one(Attempt, grant.attempt_id)).ended_at is None


@pytest.mark.parametrize("limit", ["weekly_spend_limit", "monthly_spend_limit"])
async def test_lowered_member_limits_still_apply_at_sixteen_minutes(db, scenario, limit):
    await scenario.reserve(db)
    ctx = scenario.context.organization
    member = await db.get_one(OrganizationMember, (ctx.org_id, ctx.user_id))
    setattr(member, limit, Decimal("0.01"))
    await db.commit()
    scenario.at = scenario.start + timedelta(minutes=16)
    with pytest.raises(ContractError, match="budget_exceeded"):
        await scenario.claim(db, FIRST)
    assert await db.scalar(select(Attempt)) is None
    assert (
        await db.scalar(
            select(Reservation.state).filter_by(quote_id=uuid5(scenario.context.run_id, FIRST))
        )
        == "reserved"
    )


async def test_answer_reservation_keeps_original_quote_expiry_and_consent(db, job):
    ctx, run = job
    at = datetime.now(UTC)
    until = at + timedelta(minutes=15)
    plan = {
        "quote_id": digest(["answer"]),
        "unit": "0.00600000",
        "rates": digest(["answer-price"]),
        "provider": "openai",
        "expires": until.isoformat(),
    }
    config = {
        "v": 2,
        "quote": plan,
        "paid_consent": True,
        "external_consent": True,
        "consented_at": at.isoformat(),
        "budget": plan["unit"],
    }
    run.run_config = config
    run_id = run.id
    await db.commit()
    slot = "answer/0/0/with_skill"
    intent, quote = paid.allocation(SimpleNamespace(config=config, run_id=run_id), slot)
    granted = await evaluation.claim_evaluation(db, ctx, run_id, intent, quote)
    await db.commit()
    assert granted.send
    hold = (await db.scalars(select(Reservation).filter_by(quote_id=uuid5(run_id, slot)))).one()
    assert hold.expires_at.replace(tzinfo=UTC) == until
    saved = await db.scalar(select(SkillEvaluationRun.run_config).filter_by(id=run_id))
    assert saved == config and saved["consented_at"] == at.isoformat()


@pytest.mark.parametrize("changed", ["provider", "rate_version", "max_amount"])
async def test_changed_hold_is_refused_before_the_shared_claim_entry(
    db, scenario, monkeypatch, changed
):
    await scenario.reserve(db)
    key = uuid5(scenario.context.run_id, FIRST)
    hold = (await db.scalars(select(Reservation).filter_by(quote_id=key))).one()
    setattr(hold, changed, Decimal("0.50") if changed == "max_amount" else "changed")
    await db.commit()

    async def forbidden(*args, **kwargs):
        raise AssertionError("A mismatched reservation must never enter claim_evaluation")

    monkeypatch.setattr(evaluation, "claim_evaluation", forbidden)
    with pytest.raises(ContractError, match="unreserved"):
        await scenario.claim(db, FIRST)
    assert await db.scalar(select(Attempt)) is None


@pytest.mark.parametrize("include_goal", [False, True])
async def test_only_selected_goal_cases_receive_grading_holds(db, scenario, include_goal):
    from copy import deepcopy

    from app.models.execution_contract import Effect
    from app.skills.intake.agent_schedule import build

    ctx = scenario.context
    config = deepcopy(ctx.config)
    plan = config["quote"]
    plan["options"]["case_indexes"] = [0, 1] if include_goal else [0]
    schedule = build(ctx.evals, plan["options"])
    if not include_goal:
        del plan["slot_routes"]["grade"]
    plan.update(
        calls=schedule.calls,
        slots=schedule.slots,
        maximum=len(schedule.slots),
        trials=schedule.trials,
        cost="3.70000000" if include_goal else "1.80000000",
    )
    config["budget"] = plan["cost"]
    del plan["quote_id"]
    plan["quote_id"] = digest(plan)
    run = await db.get_one(SkillEvaluationRun, ctx.run_id)
    run.run_config = config
    await db.commit()
    ctx.config.update(config)
    await scenario.reserve(db, start_trial=False)
    held = await db.scalars(
        select(Effect.slot_key)
        .join(Reservation, Reservation.effect_id == Effect.effect_id)
        .where(Reservation.state == "reserved")
    )
    slots = set(held)
    assert "agent/0/0/with_skill/9" in slots
    assert not any(s.startswith("grade/0/") for s in slots)
    assert {s for s in slots if s.startswith("grade/")} == (
        {"grade/1/0/with_skill/0", "grade/1/0/with_skill/1"} if include_goal else set()
    )
