from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.database import tenant_session
from app.models.audit_event import AuditEvent
from app.models.execution_contract import Attempt, ExecutionRequest
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake.agent_recovery import cancel_running, interrupt_running, recover_agents
from tests.conftest import TestSession
from tests.skill_intake.test_agent_resources import running as running

pytest_plugins = ["tests.execution_contract.test_evaluation"]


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
