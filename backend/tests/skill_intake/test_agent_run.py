import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.database import tenant_session_from
from app.exceptions import AppError
from app.marketplace.skill_runtime import SkillToolContext
from app.models.audit_event import AuditEvent
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import agent_lifecycle, agent_run, agent_schedule
from app.skills.intake.agent_materials import AgentMaterials
from app.skills.intake.agent_trial import TrialOutcome
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.fixture
async def agent_job(db, job, tmp_path, monkeypatch):
    owner, run = job
    evals: list[JsonValue] = [{"input": f"synthetic fixture {i}"} for i in range(8)]
    options = {
        "case_indexes": [2, 7],
        "repeats": 1,
        "baseline_comparison": True,
        "grader_model_id": "text_primary",
    }
    schedule = agent_schedule.build(evals, options)
    quote = {
        "kind": "agent",
        "tenant": str(owner.tenant_id),
        "org": str(owner.org_id),
        "user": str(owner.user_id),
        "model": "synthetic",
        "runner_version": "moldy-agent-1",
        "prompt": "independent-5",
        "trials": schedule.trials,
        "options": options,
        "slots": schedule.slots,
        "negative_indexes": [],
        "timeout": 3600,
        "trial_timeout": 120,
    }
    run.kind = "agent"
    run.runner_version = quote["runner_version"]
    run.runner_model = quote["model"]
    run.grader_prompt_version = quote["prompt"]
    run.eval_schema_version = 2
    run.run_config = {
        "v": 2,
        "paid_consent": True,
        "external_consent": True,
        "command_consent": True,
        "quote": quote,
    }
    await db.commit()
    context = SkillEvaluationContext(
        run_id=run.id,
        skill_id=run.skill_id,
        evaluation_set_id=run.evaluation_set_id,
        skill_version=run.skill_version,
        skill_content_hash=run.skill_content_hash,
        evals=evals,
        config=run.run_config,
        organization=owner,
        runtime_context=SkillToolContext(
            str(run.id), tmp_path, tmp_path, tenant_id=owner.tenant_id, user_id=owner.user_id
        ),
    )
    material = AgentMaterials("test", "source", ("main.py",), (), ())

    async def revalidate(session, ctx, *, initial):
        assert initial and ctx is context
        assert await session.scalar(select(Run.status).where(Run.id == run.id)) == "running"
        return material

    async def ready(scripts):
        assert scripts == material.scripts and not db.in_transaction()

    async def grader():
        assert not db.in_transaction()
        return True

    async def reserve(session, ctx, *, started_at):
        assert not session.in_transaction() and ctx is context and started_at == run.started_at
        return material

    monkeypatch.setattr(agent_run.agent_plan, "revalidate", revalidate)
    monkeypatch.setattr(agent_run, "evaluation_sandbox_reason", ready)
    monkeypatch.setattr(agent_run.rule_grader, "grader_available", grader)
    monkeypatch.setattr(agent_run.agent_budget, "reserve_run", reserve)
    return context, run


def _outcome(status="completed", reason=None, *, stop=None):
    return TrialOutcome(
        values={
            "status": status,
            "reason_code": reason,
            "passed": None if status == "unmeasured" else status == "completed",
            "duration_ms": 2300,
            "model_calls": 1,
            "tokens_in": 64,
            "tokens_out": 18,
            "cost_usd": Decimal("0.00312345"),
            "command_count": 0,
        },
        events=[],
        stop_reason=stop,
    )


async def _trials(db, run_id):
    return list(
        await db.scalars(select(Trial).where(Trial.run_id == run_id).order_by(Trial.created_at))
    )


def _sequence(monkeypatch, *outcomes):
    sequence = iter(outcomes)

    async def scripted(session, ctx, *, trial, started_at, deadline, materials):
        assert trial.status == "running" and not session.in_transaction()
        assert deadline > asyncio.get_running_loop().time()
        result = next(sequence)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(agent_run.agent_trial, "evaluate_trial", scripted)


async def test_grading_only_after_last_trial_and_preserves_original_indexes(
    db, agent_job, monkeypatch
):
    context, run = agent_job
    original = agent_lifecycle.mark_completed

    async def finish(session, parent, summary):
        assert parent.status == "grading"
        assert all(row.completed_at for row in await _trials(session, parent.id))
        return await original(session, parent, summary)

    monkeypatch.setattr(agent_lifecycle, "mark_completed", finish)
    _sequence(monkeypatch, *[_outcome()] * 4)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "completed" and saved.completed_at
    assert not db.in_transaction()
    assert saved.summary and saved.benchmark and saved.usage and saved.case_results
    assert saved.summary["passed_count"] == 2 and saved.summary["pass_rate"] == 1
    assert saved.benchmark["valid"] == 2
    assert all(isinstance(row, dict) for row in saved.case_results)
    assert [row["case_index"] for row in saved.case_results if isinstance(row, dict)] == [2, 7]
    assert saved.usage and saved.usage["exact_cost_usd"] == "0.01249380"
    assert saved.usage["tokens_in"] == 256 and saved.usage["model_calls"] == 4
    assert saved.runner_model == "synthetic" and saved.grader_prompt_version == "independent-5"
    assert await db.scalar(
        select(AuditEvent.id).where(AuditEvent.action == "skill_evaluation.run_complete")
    )


async def test_unmeasured_trials_are_complete_with_no_pass_rate(db, agent_job, monkeypatch):
    context, run = agent_job
    _sequence(monkeypatch, *[_outcome("unmeasured", "evidence_missing")] * 4)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "completed"
    assert saved.summary and saved.usage and saved.benchmark
    assert saved.summary["reason_code"] == "evidence_missing"
    assert saved.summary["pass_rate"] is None and saved.summary["failed_count"] == 0
    assert saved.benchmark["valid"] == 0 and saved.benchmark["requested"] == 2
    assert saved.usage["model_calls"] == 4


@pytest.mark.parametrize("reason", ["step_limit", "context_limit", "tool_limit", "trial_timeout"])
async def test_trial_failure_does_not_abort_other_pairs(db, agent_job, monkeypatch, reason):
    context, run = agent_job
    _sequence(monkeypatch, *[_outcome("failed", reason)] * 4)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "completed"
    assert saved.summary and saved.usage and saved.benchmark
    assert saved.summary["failed_count"] == 2 and saved.summary["pass_rate"] == 0
    assert saved.benchmark["valid"] == 2 and saved.usage["model_calls"] == 4


@pytest.mark.parametrize("consecutive", [True, False])
async def test_only_successive_sandbox_outages_stop_the_run(
    db, agent_job, monkeypatch, consecutive
):
    context, run = agent_job
    outage = _outcome("unmeasured", "sandbox_error")
    rest = [outage, _outcome()] if consecutive else [_outcome(), outage]
    _sequence(monkeypatch, outage, *rest, _outcome())
    saved = await agent_run.execute(db, context, run)
    assert saved.usage
    if consecutive:
        assert saved.status == "failed" and saved.error_message == "sandbox_error"
        assert saved.usage["model_calls"] == 2
    else:
        assert saved.status == "completed" and saved.usage["model_calls"] == 4


@pytest.mark.parametrize("reason", ["provider_over_limit", "provider_blocked", "run_timeout"])
async def test_provider_stop_or_timeout_keeps_previous_work(db, agent_job, monkeypatch, reason):
    context, run = agent_job
    _sequence(monkeypatch, _outcome(), _outcome("unmeasured", reason, stop=reason))
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == reason
    assert saved.usage and saved.usage["exact_cost_usd"] == "0.00624690"
    rows = await _trials(db, saved.id)
    assert {r.status for r in rows} == {"completed", "unmeasured"}
    assert all(r.completed_at for r in rows)


@pytest.mark.parametrize("reason", ["quote_expired", "evaluation_changed", "budget_exceeded"])
async def test_denied_start_creates_no_trials(db, agent_job, monkeypatch, reason):
    context, run = agent_job

    async def denied(*args, **kwargs):
        raise AppError(reason, "synthetic private failure", 409)

    monkeypatch.setattr(agent_run.agent_budget, "reserve_run", denied)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == reason
    assert saved.summary and saved.summary["reason_code"] == reason
    assert not await _trials(db, saved.id)
    assert "private" not in str(saved.summary)


async def test_deadline_is_based_on_original_start(db, agent_job):
    context, run = agent_job
    run.started_at = utc_now_naive() - timedelta(hours=1)
    await db.commit()
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == "run_timeout"
    assert not await _trials(db, saved.id)


async def test_unexpected_failure_never_records_private_exception(db, agent_job, monkeypatch):
    context, run = agent_job
    _sequence(monkeypatch, _outcome(), RuntimeError("synthetic private failure"))
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == "evaluation_interrupted"
    assert "private" not in str(saved.summary)
    assert {(t.status, t.reason_code) for t in await _trials(db, saved.id)} == {
        ("completed", None),
        ("unmeasured", "evaluation_interrupted"),
    }


@pytest.mark.parametrize("key", ["paid_consent", "external_consent", "command_consent", "cancel"])
async def test_monitor_cancels_in_flight_work_from_separate_session(
    concurrent_sqlite_sessions, db, agent_job, monkeypatch, key
):
    context, run = agent_job
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def wait_for_cancel(session, *args, **kwargs):
        assert not session.in_transaction()
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(agent_run.agent_trial, "evaluate_trial", wait_for_cancel)
    async with asyncio.timeout(30):
        task = asyncio.create_task(agent_run.execute(db, context, run))
        try:
            await entered.wait()
            async with tenant_session_from(db, context.organization) as editor:
                target = await editor.get_one(Run, context.run_id)
                if key == "cancel":
                    target.cancellation_requested_at = utc_now_naive()
                else:
                    assert target.run_config
                    target.run_config = {**target.run_config, key: False}
                await editor.commit()
            saved = await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    assert stopped.is_set() and saved.status == "cancelled"
    assert saved.summary and saved.summary["reason_code"] == "cancelled"
    assert [(r.status, r.reason_code) for r in await _trials(db, saved.id)] == [
        ("unmeasured", "cancelled")
    ]


@pytest.mark.parametrize(
    "key",
    [
        "paid_consent",
        "external_consent",
        "command_consent",
        "runner_version",
        "runner_model",
        "skill_version",
    ],
)
async def test_changed_approval_or_run_identity_before_trial_commit(
    db, agent_job, monkeypatch, key
):
    context, run = agent_job

    async def change(session, *args, **kwargs):
        parent = await session.get_one(Run, context.run_id)
        if key.endswith("_consent"):
            await session.execute(
                update(Run)
                .where(Run.id == context.run_id)
                .values(run_config={**parent.run_config, key: 1})
            )
        else:
            setattr(parent, key, "changed")
        await session.commit()
        return _outcome()

    monkeypatch.setattr(agent_run.agent_trial, "evaluate_trial", change)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == "evaluation_changed"
    assert [(trial.status, trial.reason_code) for trial in await _trials(db, saved.id)] == [
        ("unmeasured", "evaluation_changed")
    ]


async def test_shutdown_closes_persisted_trial_before_propagating_cancellation(
    db, agent_job, monkeypatch
):
    context, run = agent_job
    _sequence(monkeypatch, _outcome(), asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await agent_run.execute(db, context, run)
    current = await db.get_one(Run, context.run_id)
    assert current.status == "failed" and current.error_message == "evaluation_interrupted"
    assert {(t.status, t.reason_code) for t in await _trials(db, current.id)} == {
        ("completed", None),
        ("unmeasured", "evaluation_interrupted"),
    }


async def test_cleanup_verification_is_required_to_complete(db, agent_job, monkeypatch):
    context, run = agent_job
    _sequence(monkeypatch, *[_outcome()] * 4)

    async def failed(*args, **kwargs):
        return False

    monkeypatch.setattr(agent_run.agent_resources, "cleanup_run", failed)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == "sandbox_error"
    assert saved.usage and saved.usage["exact_cost_usd"] == "0.01249380"


@pytest.mark.parametrize("key", ["grader", "sandbox"])
async def test_unavailable_dependency_blocks_reservation(db, agent_job, monkeypatch, key):
    context, run = agent_job

    async def absent(*args):
        return "sandbox_unavailable" if key == "sandbox" else False

    async def forbidden(*args, **kwargs):
        pytest.fail("resource preflight must precede any budget allocation")

    if key == "sandbox":
        monkeypatch.setattr(agent_run, "evaluation_sandbox_reason", absent)
    else:
        monkeypatch.setattr(agent_run.rule_grader, "grader_available", absent)
    monkeypatch.setattr(agent_run.agent_budget, "reserve_run", forbidden)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == key + "_unavailable"
    assert not await _trials(db, context.run_id)


async def test_unsent_confirmation_replaces_tentative_usage_on_shutdown(db, agent_job, monkeypatch):
    context, run = agent_job
    first = context.config["quote"]["trials"][0]
    slot = f"agent/{first['case_index']}/{first['repeat_index']}/{first['arm']}/0"
    pending = _outcome("unmeasured", "provider_blocked", stop="provider_blocked")
    pending.values.update(tokens_in=None, tokens_out=None, cost_usd=None)
    pending.events.append({"slot": slot, "cost_usd": None})
    _sequence(monkeypatch, pending)

    async def ledger(session, owner, run_id, *, include_unsent=False):
        assert run_id == context.run_id and owner == context.organization
        return [{"slot": slot, "unsent": True}] if include_unsent else []

    monkeypatch.setattr(agent_lifecycle.agent_budget, "usage_for_run", ledger)
    saved = await agent_run.execute(db, context, run)
    assert saved.status == "failed" and saved.error_message == "provider_blocked"
    assert saved.usage and saved.usage["measurement_state"] == "not_called"
    assert saved.usage["model_calls"] == 0 and saved.usage["exact_cost_usd"] == "0.00000000"
