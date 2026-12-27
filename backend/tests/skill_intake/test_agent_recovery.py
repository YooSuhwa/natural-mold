from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.database import tenant_session
from app.models.audit_event import AuditEvent
from app.models.execution_contract import Attempt, ExecutionRequest, Participant
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.execution_contract.evaluation import finish_evaluation
from app.services.execution_contract.identity import digest
from app.services.execution_contract.settlement import Evidence, reconcile
from app.services.skill_evaluation_service import cancel_run
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake.agent_recovery import cancel_running, interrupt_running, recover_agents
from tests.conftest import TestSession
from tests.execution_contract.test_agent_budget import FIRST, GRADE, SECOND
from tests.execution_contract.test_agent_budget import scenario as scenario
from tests.execution_contract.test_agent_receipts import charge, hold_for, spend
from tests.execution_contract.test_evaluation import job as job
from tests.skill_intake.test_agent_resources import running as running

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


async def test_cancel_is_atomic_scoped_and_idempotent_without_rls(db, running):
    ctx, run_id, finished, active = running
    done = await db.get_one(Trial, finished)
    done.status, done.passed, done.cost_usd = "completed", True, Decimal("0.03")
    await db.commit()
    for other in (
        replace(ctx, org_id=uuid4()),
        replace(ctx, user_id=uuid4()),
        replace(ctx, tenant_id=uuid4()),
    ):
        async with tenant_session(other, maker=TestSession) as foreign:
            with pytest.raises(SkillEvaluationExecutionError, match="evaluation_changed"):
                await cancel_running(foreign, await foreign.get_one(Run, run_id))
            with pytest.raises(SkillEvaluationExecutionError, match="evaluation_changed"):
                await interrupt_running(foreign, other, run_id, "cancelled")
    run = await db.get_one(Run, run_id)
    run.status = "cancelled"
    run.cancellation_requested_at = run.completed_at = utc_now_naive()
    assert await cancel_running(db, run) == 1
    await db.rollback()
    run = await db.get_one(Run, run_id)
    assert run.status == "running"
    assert (await db.get_one(Trial, active)).status == "running"
    run.status = "cancelled"
    run.cancellation_requested_at = run.completed_at = utc_now_naive()
    assert await cancel_running(db, run) == 1
    assert await cancel_running(db, run) == 0
    await db.commit()
    saved = await db.get_one(Trial, active)
    assert saved.status == "unmeasured" and saved.reason_code == "cancelled"
    assert saved.completed_at == run.completed_at and saved.passed is None
    assert saved.cost_usd is None
    finished_trial = await db.get_one(Trial, finished)
    assert finished_trial.status == "completed" and finished_trial.passed
    assert finished_trial.cost_usd == Decimal("0.03")


@pytest.mark.parametrize("state", ["running", "grading", "cancelled", "failed", "completed"])
async def test_recovery_closes_only_unfinished_trials_and_never_requeues(db, running, state):
    _, run_id, done_id, current_id = running
    run = await db.get_one(Run, run_id)
    run.status = state
    if state in {"cancelled", "failed", "completed"}:
        run.completed_at = utc_now_naive()
    done = await db.get_one(Trial, done_id)
    done.status = "failed"
    done.passed = False
    done.reason_code = "step_limit"
    done.model_calls = 1
    done.tokens_in, done.tokens_out = 10, 2
    done.cost_usd = Decimal("0")
    await db.commit()
    assert await recover_agents(TestSession) == 1
    assert await recover_agents(TestSession) == 0
    async with TestSession() as saved:
        terminal = await saved.get_one(Run, run_id)
        interrupted = state in {"running", "grading"}
        assert terminal.status == ("failed" if interrupted else state)
        assert terminal.started_at == run.started_at and terminal.run_config == run.run_config
        assert terminal.completed_at
        if interrupted:
            assert (terminal.summary or {}).get("reason_code") == "evaluation_interrupted"
            assert (
                await saved.scalars(
                    select(AuditEvent.action).where(
                        AuditEvent.target_id == str(run_id),
                        AuditEvent.action == "skill_evaluation.run_fail",
                    )
                )
            ).one() == "skill_evaluation.run_fail"
        current = await saved.get_one(Trial, current_id)
        assert current.status == "unmeasured" and current.passed is None
        assert current.reason_code == (
            "cancelled" if state == "cancelled" else "evaluation_interrupted"
        )
        assert current.cost_usd is None and current.model_calls is None
        original = await saved.get_one(Trial, done_id)
        assert original.status == "failed" and original.reason_code == "step_limit"
        assert original.tokens_in == 10 and original.cost_usd == 0
        assert not await saved.scalar(select(Attempt))
        assert not await saved.scalar(select(ExecutionRequest))


@pytest.mark.parametrize("stop", ["interrupt", "cancel", "settled", "unknown"])
async def test_repair_uses_only_real_receipts_and_never_resends(db, scenario, stop):
    context = scenario.context
    run = await db.get_one(Run, context.run_id)
    quote = {
        **scenario.plan,
        "model": "synthetic",
        "runner_version": "moldy-agent-1",
        "prompt": "independent-5",
    }
    del quote["quote_id"]
    quote["quote_id"] = digest(quote)
    run.run_config = {**context.config, "quote": quote}
    await db.commit()
    context.config["quote"] = quote
    await scenario.reserve(db)
    first = await scenario.claim(db)
    await db.commit()
    line = charge(scenario, first.attempt_id)
    await reconcile(db, first.attempt_id, Evidence("charged", FIRST), (line,))
    await db.commit()
    if stop == "unknown":
        await scenario.claim(db, SECOND)
        await db.commit()
    if stop in {"cancel", "settled"}:
        if stop == "cancel":
            await cancel_run(db, run, reason="user")
            assert run.status == "cancelled" and run.cancellation_reason == "user_requested"
            assert (run.usage or {}).get("exact_cost_usd") == "0.00006000"
        else:
            run.status = "cancelled"
            run.completed_at = run.cancellation_requested_at = utc_now_naive()
            await finish_evaluation(db, context.organization, run.id)
        await db.commit()
    assert await recover_agents(TestSession) == 1
    assert await recover_agents(TestSession) == 0
    async with TestSession() as saved:
        terminal = await saved.get_one(Run, context.run_id)
        cancelled = stop in {"cancel", "settled"}
        assert terminal.status == ("cancelled" if cancelled else "failed")
        request = await saved.scalar(
            select(ExecutionRequest.state)
            .join(Participant, Participant.request_id == ExecutionRequest.request_id)
            .where(Participant.job_id == terminal.id, Participant.run_source == "skill_evaluation")
        )
        assert request == ("canceled" if cancelled else "failed")
        assert terminal.started_at == scenario.start.replace(tzinfo=None)
        assert terminal.run_config == context.config
        trial = (await saved.scalars(select(Trial).where(Trial.run_id == context.run_id))).one()
        assert trial.status == "unmeasured" and trial.passed is None
        assert trial.reason_code == ("cancelled" if cancelled else "evaluation_interrupted")
        usage = terminal.usage or {}
        assert usage["known_cost_usd"] == 0.00006
        assert (terminal.summary or {}).get("pass_rate") is None
        assert (await hold_for(saved, scenario, GRADE)).state == "released"
        assert (await hold_for(saved, scenario, FIRST)).state == "settled"
        assert (await spend(saved)).total_cost_usd == line.amount
        if stop == "unknown":
            assert (await hold_for(saved, scenario, SECOND)).state == "unknown"
            assert trial.model_calls == 2
            assert trial.cost_usd is None and trial.tokens_in is None and trial.tokens_out is None
            assert usage["cost_usd"] is None and usage["measurement_state"] == "partial"
            assert usage["known_tokens_in"] == 10
        else:
            assert (await hold_for(saved, scenario, SECOND)).state == "released"
            assert trial.model_calls == 1 and trial.tokens_in == 10 and trial.tokens_out == 2
            assert trial.cost_usd == Decimal("0.00006000")
            assert usage["exact_cost_usd"] == "0.00006000"
            assert usage["measurement_state"] == "complete"
            assert (await saved.scalars(select(Attempt.attempt_id))).one() == first.attempt_id


async def test_locked_cancellation_wins_over_a_stale_worker_object(db, running):
    ctx, run_id, _, active = running
    stale = await db.get_one(Run, run_id)
    completed = utc_now_naive()
    await db.execute(
        update(Run)
        .where(Run.id == run_id)
        .values(status="cancelled", completed_at=completed, cancellation_requested_at=completed)
        .execution_options(synchronize_session=False)
    )
    assert stale.status == "running"
    assert await interrupt_running(db, ctx, run_id, "evaluation_interrupted") == 2
    saved = await db.get_one(Trial, active)
    assert saved.reason_code == "cancelled"
    assert saved.completed_at == completed


@pytest.mark.parametrize("charged", [False, True])
async def test_cancelled_grant_later_proved_unsent_discards_only_the_provisional_call(
    db, scenario, charged
):
    await scenario.reserve(db)
    if charged:
        sent = await scenario.claim(db)
        await db.commit()
        bill = charge(scenario, sent.attempt_id)
        await reconcile(db, sent.attempt_id, Evidence("charged", FIRST), (bill,))
        await db.commit()
    slot = SECOND if charged else FIRST
    grant = await scenario.claim(db, slot)
    await db.commit()
    run = await db.get_one(Run, scenario.context.run_id)
    run.status = "cancelled"
    run.completed_at = run.cancellation_requested_at = utc_now_naive()
    assert await cancel_running(db, run) == 1
    assert (run.usage or {}).get("model_calls") == 1 + int(charged)
    assert (run.usage or {}).get("cost_usd") is None
    await db.commit()
    proof = Evidence("unsent", "test", uuid4(), "confirmed_no_send")
    await reconcile(db, grant.attempt_id, proof)
    await db.commit()
    assert await recover_agents(TestSession) == 1
    async with TestSession() as saved:
        trial = (await saved.scalars(select(Trial).where(Trial.run_id == run.id))).one()
        assert (await hold_for(saved, scenario, slot)).state == "released"
        assert trial.model_calls == int(charged)
        assert trial.tokens_in == (10 if charged else 0)
        assert trial.tokens_out == (2 if charged else 0)
        assert trial.cost_usd == (Decimal("0.00006000") if charged else Decimal(0))
        parent = await saved.get_one(Run, run.id)
        assert parent.status == "cancelled"
        assert (parent.usage or {}).get("model_calls") == int(charged)
        assert (parent.usage or {}).get("cost_usd") == (0.00006 if charged else 0)
