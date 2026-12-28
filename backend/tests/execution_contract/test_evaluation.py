from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select

from app.config import settings
from app.exceptions import AppError
from app.hooks.base import ModelCharge
from app.marketplace.skill_runtime import SkillToolContext
from app.models.execution_contract import Attempt, ExecutionRequest, Participant
from app.services.execution_contract.budget import Quote
from app.services.execution_contract.evaluation import (
    bind_evaluation,
    claim_evaluation,
    finish_evaluation,
)
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_worker_state import mark_running
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import evaluation_send
from tests.authz.test_f13_skill_evaluation import _enforce
from tests.conftest import make_user
from tests.execution_contract.test_budget import intent
from tests.skill_intake.send_paths import paths_taken

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.fixture
async def job(db, queued, private_scopes, monkeypatch):
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    _enforce(
        monkeypatch,
        (f"user:{queued.user_id}", "can_edit", f"skill:{queued.skill_id}"),
        (f"user:{queued.user_id}", "can_use", f"skill:{queued.skill_id}"),
    )
    await mark_running(db, queued)
    await db.commit()
    return private_scopes.first, queued


@pytest.fixture(autouse=True, params=["legacy", "llm_gateway"])
async def quoted_path(request, db, job):
    """The run's quote names one path."""
    ctx, run = job
    quote = {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "tenant": str(ctx.tenant_id),
        "quote_id": intent().plan,
        "send_path": request.param,
    }
    run.run_config = {"quote": quote}
    await db.commit()


async def send(db, ctx, run, claim):
    """Send the claimed call as the worker does, and return how many requests left."""
    sent = []

    async def answer():
        sent.append("request")

    context = SkillEvaluationContext(
        run_id=run.id,
        skill_id=run.skill_id,
        evaluation_set_id=run.evaluation_set_id,
        skill_version=run.skill_version,
        skill_content_hash=run.skill_content_hash,
        evals=[],
        runtime_context=SkillToolContext("run", Path(), Path(), tenant_id=ctx.tenant_id),
        organization=ctx,
        config=run.run_config,
    )
    await evaluation_send.dispatch(
        db,
        context,
        intent().slot,
        claim,
        seconds=30,
        legacy=answer,
        call=lambda guard: guard.send(answer, measure=lambda _: None),
        key=evaluation_send.SavedKey(uuid4()),
    )
    return len(sent)


async def test_evaluation_single_charge_without_a_chat(db, job, monkeypatch):
    ctx, run = job
    quote = Quote(Decimal(5), "v1", "test")
    first = await claim_evaluation(db, ctx, run.id, intent(), quote)
    assert first.send
    await db.commit()
    assert await send(db, ctx, run, first) == 1
    repeated = await claim_evaluation(db, ctx, run.id, intent(), quote)
    assert not repeated.send and repeated.attempt_id == first.attempt_id
    await db.commit()
    with pytest.raises(AppError):
        await send(db, ctx, run, repeated)
    assert await paths_taken(db) == {run.run_config["quote"]["send_path"]}
    actor = (await db.scalars(select(Participant))).one()
    assert actor.job_id == run.id and actor.run_id is None
    assert (await db.get(Attempt, first.attempt_id)).run_id is None
    line = Line.measured(ModelCharge(uuid4(), 2, 1, 2, None, datetime.now(UTC).date()))
    for _ in range(2):
        result = await reconcile(db, first.attempt_id, Evidence("charged", "provider"), (line,))
        assert result.actual == 2
        await db.commit()
    run.status = "completed"
    await db.commit()
    monkeypatch.setattr(settings, "execution_contract_stopped", True)
    await finish_evaluation(db, ctx, run.id)
    assert (await db.get(ExecutionRequest, actor.request_id)).state == "succeeded"


async def test_evaluation_checks_scope_cancellation_and_revocation(
    db, job, private_scopes, monkeypatch
):
    ctx, run = job
    with pytest.raises(ContractError):
        await bind_evaluation(db, private_scopes.second, run.id)
    await bind_evaluation(db, ctx, run.id)
    await db.commit()
    _enforce(monkeypatch)
    with pytest.raises(ContractError, match="denied"):
        await bind_evaluation(db, ctx, run.id)
    _enforce(
        monkeypatch,
        (f"user:{run.user_id}", "can_edit", f"skill:{run.skill_id}"),
        (f"user:{run.user_id}", "can_use", f"skill:{run.skill_id}"),
    )
    run.cancellation_requested_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    with pytest.raises(ContractError, match="stale"):
        await bind_evaluation(db, ctx, run.id)
    assert not await db.scalar(select(Attempt))


@pytest.mark.parametrize("status", ["failed", "cancelled", "completed"])
async def test_failure_quarantines_unknown_send_and_accepts_late_charge(db, job, status):
    from app.models.execution_contract import Effect, Reservation

    ctx, run = job
    claim = await claim_evaluation(db, ctx, run.id, intent(), Quote(Decimal(5), "v1", "test"))
    await db.commit()
    assert await send(db, ctx, run, claim) == 1
    run.status = status
    await db.commit()
    await finish_evaluation(db, ctx, run.id)
    await db.commit()
    attempt = await db.get_one(Attempt, claim.attempt_id)
    assert attempt.outcome == "unknown" and attempt.ended_at
    assert await db.scalar(select(Effect.state)) == "unknown"
    assert await db.scalar(select(Reservation.state)) == "unknown"
    from app.models.execution_contract import ChargeLink
    from app.models.spend_event import SpendEvent

    event_id = uuid5(claim.attempt_id, "model")
    line = Line.measured(ModelCharge(event_id, 2, 1, 2, None, datetime.now(UTC).date()))
    for _ in range(2):
        posted = await reconcile(db, claim.attempt_id, Evidence("charged", "late"), (line,))
        assert posted.actual == 2
        await db.commit()
    (link,) = list(await db.scalars(select(ChargeLink)))
    (event,) = list(await db.scalars(select(SpendEvent)))
    assert link.attempt_id == claim.attempt_id
    assert link.event_id == event.event_id == event_id
    assert event.settled_at and link.amount == event.cost_usd == 2
    assert await db.scalar(select(Reservation.state)) == "settled"


async def test_account_disabled_after_access_planning_cannot_send(db, job, monkeypatch):
    from app.models.user import User
    from app.services.skill_evaluation_access import SkillEvaluationAccessPlanner

    ctx, run = job
    original = SkillEvaluationAccessPlanner.authorize

    async def suspend(self, session, record):
        target = await original(self, session, record)
        user = await session.get_one(User, ctx.user_id)
        user.is_active = False
        await session.flush()
        return target

    monkeypatch.setattr(SkillEvaluationAccessPlanner, "authorize", suspend)
    with pytest.raises(ContractError, match="denied"):
        await claim_evaluation(db, ctx, run.id, intent(), Quote(Decimal(5), "v1", "test"))
    assert not await db.scalar(select(Attempt))


async def test_evaluation_rejects_foreign_case_owner_before_reserving(db, job):
    from app.models.execution_contract import Reservation
    from app.models.skill_evaluation import SkillEvaluationSet

    ctx, run = job
    cases = await db.get_one(SkillEvaluationSet, run.evaluation_set_id)
    other = await make_user(db)
    assert other.id != ctx.user_id
    cases.user_id = other.id
    await db.commit()
    with pytest.raises(ContractError, match="denied"):
        await claim_evaluation(db, ctx, run.id, intent(), Quote(Decimal(5), "v1", "test"))
    assert not await db.scalar(select(Reservation))
    assert not await db.scalar(select(Attempt))
