import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.authz.org_context import active_memberships
from app.config import settings
from app.database import tenant_session
from app.models.execution_contract import Attempt
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.skill_evaluation_service import SkillEvaluationRunNotCancellable, cancel_run
from app.services.skill_evaluation_worker_leader import claim_recovery, own_evaluation
from app.services.skill_evaluation_worker_state import mark_completed
from app.services.skill_evaluation_worker_types import SkillEvaluationResult
from app.skills.intake import agent_resources
from app.skills.intake.agent_recovery import recover_agents
from app.skills.intake.agent_workspace import TrialWorkspace
from app.skills.intake.evaluation_trials import add_trial, cleanup_query, trial_query
from tests.integration.test_skill_evaluation_trial_resources_pg import _seed
from tests.integration.test_skill_evaluation_trial_resources_pg import (
    isolated_urls as isolated_urls,
)
from tests.integration.test_skill_evaluation_trial_resources_pg import pg_engines as pg_engines


@pytest.fixture
async def interrupted(pg_engines, monkeypatch, tmp_path):
    owner, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    sample, run_id = await _seed(owner)
    ctx = sample.ctx
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with tenant_session(ctx, maker=sessions) as db:
        run = await db.get_one(Run, run_id)
        run.started_at = utc_now_naive()
        run.runner_model = "synthetic"
        run.skill_version = "v2"
        run.skill_content_hash = "1" * 64
        run.run_config = {
            "v": 2,
            "paid_consent": True,
            "command_consent": True,
            "external_consent": True,
            "quote": {
                "kind": "agent",
                "model": "synthetic",
                "runner_version": "moldy-agent-1",
                "prompt": "independent-5",
                "slots": ["agent/2/0/with_skill/0", "agent/2/0/without_skill/0"],
                "options": {
                    "repeats": 1,
                    "baseline_comparison": True,
                    "case_indexes": [2, 7],
                    "grader_model_id": "text_primary",
                },
                "trials": [
                    {"case_index": index, "repeat_index": 0, "arm": arm}
                    for index in (2, 7)
                    for arm in ("with_skill", "without_skill")
                ],
            },
        }
        first = await add_trial(db, ctx, run_id, case_index=2, repeat_index=0, arm="with_skill")
        assert first
        first.status = "completed"
        first.completed_at = utc_now_naive()
        first.passed = True
        first.model_calls = 1
        first.tokens_in = 40
        first.tokens_out = 21
        first.cost_usd = Decimal("0.12345678")
        last = await add_trial(db, ctx, run_id, case_index=2, repeat_index=0, arm="without_skill")
        assert last
        await db.commit()
    return sessions, ctx, run, first.id, last.id


async def test_live_owner_survives_leader_replacement_then_recovers_without_resending(
    interrupted, monkeypatch, tmp_path, pg_engines
):
    sessions, ctx, run, first_id, last_id = interrupted
    admin, app = pg_engines
    key = uuid4()
    root = tmp_path / "skill-evaluation-runs" / str(run.id) / str(last_id)
    verified = False

    async def authorize(_argv):
        raise AssertionError("recovery must not start a command")

    async def cleanup(run_id, trial_id, resource_key, sandbox_id, *, require_match):
        assert (run_id, trial_id, resource_key) == (run.id, last_id, key)
        assert sandbox_id is None and require_match
        async with admin.connect() as monitor:
            assert not await monitor.scalar(
                text("""
                    SELECT 1 FROM pg_stat_activity
                    WHERE datname=current_database() AND usename=:role
                    AND state LIKE 'idle in transaction%'
                """),
                {"role": app.url.username},
            )
        async with tenant_session(ctx, maker=sessions) as rival:
            assert not await claim_recovery(rival, run_id)
        return verified

    monkeypatch.setattr(agent_resources, "cleanup_evaluation_sandbox", cleanup)
    async with (
        tenant_session(ctx, maker=sessions) as db,
        own_evaluation(db, run.id) as acquired,
    ):
        assert acquired
        assert await agent_resources.reserve_workspace(db, ctx, run.id, last_id)
        TrialWorkspace.open(
            run_id=run.id, trial_id=last_id, slug="demo", scripts=(), skill=(), inputs=()
        )
        hooks = agent_resources.sandbox_hooks(db, ctx, run.id, last_id, authorize)
        assert await hooks.reserve(key)
        assert not db.in_transaction()
        await recover_agents(sessions)
        assert (await db.get_one(Run, run.id)).status == "running"
        assert (await db.get_one(Trial, last_id)).status == "running"
        assert root.exists()
        await db.commit()
    await recover_agents(sessions)
    async with tenant_session(ctx, maker=sessions) as db:
        assert not await db.scalar(active_memberships(ctx.user_id))
        closed = await db.get_one(Run, run.id)
        assert closed.status == "failed" and closed.completed_at
        assert closed.started_at == run.started_at and closed.run_config == run.run_config
        assert closed.runner_model == "synthetic" and closed.runner_version == "moldy-agent-1"
        assert closed.grader_prompt_version == "independent-5" and closed.eval_schema_version == 2
        assert closed.skill_version == "v2" and closed.skill_content_hash == "1" * 64
        assert (closed.summary or {}).get("reason_code") == "evaluation_interrupted"
        assert (closed.summary or {}).get("case_count") == 1
        assert (closed.summary or {}).get("pass_rate") == 1
        assert (closed.usage or {}).get("known_cost_usd") == 0.12345678
        assert (closed.usage or {}).get("known_tokens_in") == 40
        assert (closed.usage or {}).get("cost_usd") is None
        assert closed.cleanup_pending and not root.exists()
        done = await db.get_one(Trial, first_id)
        assert done.status == "completed" and done.passed
        assert done.cost_usd == Decimal("0.12345678") and done.tokens_in == 40
        unfinished = await db.get_one(Trial, last_id)
        assert unfinished.status == "unmeasured" and unfinished.passed is None
        assert unfinished.reason_code == "evaluation_interrupted"
        assert unfinished.cost_usd is None and unfinished.completed_at == closed.completed_at
        assert not await db.scalar(trial_query(ctx, run.id).where(Trial.case_index == 7))
        assert (await db.scalars(cleanup_query(ctx, run.id))).one().resource_key == key
    verified = True
    await recover_agents(sessions)
    await recover_agents(sessions)
    async with tenant_session(ctx, maker=sessions) as db:
        assert not await db.scalar(cleanup_query(ctx, run.id))
        final = await db.get_one(Run, run.id)
        assert final.completed_at == closed.completed_at and not final.cleanup_pending
        assert final.status == "failed"
        assert not await db.scalar(select(Attempt))


async def test_cancelled_parent_with_no_open_contract_still_closes_its_running_trial(interrupted):
    sessions, ctx, run, first_id, last_id = interrupted
    async with tenant_session(ctx, maker=sessions) as db:
        saved = await db.get_one(Run, run.id)
        saved.status = "cancelled"
        saved.completed_at = saved.cancellation_requested_at = utc_now_naive()
        await db.commit()
    await recover_agents(sessions)
    await recover_agents(sessions)
    async with tenant_session(ctx, maker=sessions) as db:
        final = await db.get_one(Run, run.id)
        assert final.status == "cancelled" and final.completed_at == saved.completed_at
        assert (final.summary or {}).get("case_count") == 1
        assert (final.usage or {}).get("known_cost_usd") == 0.12345678
        assert (await db.get_one(Trial, first_id)).status == "completed"
        pending = await db.get_one(Trial, last_id)
        assert pending.status == "unmeasured" and pending.reason_code == "cancelled"
        assert pending.completed_at == final.completed_at


async def _wait_for_lock(db, pid, task):
    blocked = text("""
        SELECT pg_backend_pid() = ANY(pg_blocking_pids(pid))
        FROM pg_stat_activity WHERE datname=current_database() AND pid=:waiter
    """)
    async with asyncio.timeout(60):
        while not await db.scalar(blocked, {"waiter": pid}):
            if task.done():
                await task
                pytest.fail("the competing operation did not wait for the parent lock")


@pytest.mark.parametrize("first", ["cancel", "complete"])
async def test_trial_start_and_final_commit_follow_the_parent_cancellation_lock(interrupted, first):
    sessions, ctx, run, first_id, last_id = interrupted
    waiting = asyncio.get_running_loop().create_future()

    async def race():
        async with tenant_session(ctx, maker=sessions) as other:
            stale = await other.get_one(Run, run.id)
            waiting.set_result(await other.scalar(text("SELECT pg_backend_pid()")))
            if first == "cancel":
                assert not await add_trial(
                    other, ctx, run.id, case_index=7, repeat_index=0, arm="with_skill"
                )
                assert not await mark_completed(
                    other, stale, SkillEvaluationResult(summary={}, benchmark={}, case_results=[])
                )
                await other.commit()
            else:
                with pytest.raises(SkillEvaluationRunNotCancellable):
                    await cancel_run(other, stale, reason="user")

    async with tenant_session(ctx, maker=sessions) as db:
        locked = await db.get_one(Run, run.id, with_for_update=True)
        if first == "cancel":
            await cancel_run(db, locked, reason="user")
            assert locked.status == "cancelled" and locked.cancellation_reason == "user_requested"
            assert (await db.get_one(Trial, last_id)).reason_code == "cancelled"
        else:
            last = await db.get_one(Trial, last_id)
            last.status, last.passed, last.completed_at = "completed", False, utc_now_naive()
            locked.status = "completed"
            locked.completed_at = utc_now_naive()
            await db.flush()
        async with asyncio.TaskGroup() as group, asyncio.timeout(90):
            task = group.create_task(race())
            await _wait_for_lock(db, await waiting, task)
            await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        final = await db.get_one(Run, run.id)
        assert final.status == ("cancelled" if first == "cancel" else "completed")
        assert (await db.get_one(Trial, first_id)).status == "completed"
        result = await db.get_one(Trial, last_id)
        assert result.status == ("unmeasured" if first == "cancel" else "completed")
        assert not await db.scalar(trial_query(ctx, run.id).where(Trial.case_index == 7))
