from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.authz.org_context import OrgContext
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.organization import OrganizationMember, Tenant
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.services import skill_evaluation_worker as runtime
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills import intake
from app.skills.intake import paid
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.skill_intake.test_agent_materials import BUNDLE, install


@pytest.fixture
async def agent_run(db, client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, BUNDLE)
    return await persist_agent(db, ctx, skill, cases)


async def persist_agent(db, ctx, skill, cases, *, policy_revision=0):
    run = Run(
        user_id=ctx.user_id,
        skill_id=skill.id,
        evaluation_set_id=cases.id,
        kind="agent",
        skill_content_hash=skill.content_hash,
        skill_version=skill.version,
        runner_model="local-fixture",
        runner_version="moldy-agent-1",
        grader_prompt_version="independent-5",
        run_config={
            "v": 2,
            "paid_consent": True,
            "external_consent": True,
            "command_consent": True,
            "quote": {
                "kind": "agent",
                "tenant": str(ctx.tenant_id),
                "user": str(ctx.user_id),
                "org": str(ctx.org_id),
                "policy_revision": policy_revision,
            },
            "pins": paid.pins(skill, cases),
        },
    )
    db.add(run)
    await db.commit()
    return run


def stub_agent(monkeypatch, execute):
    monkeypatch.setattr(intake, "agent_run", SimpleNamespace(execute=execute), raising=False)


async def never_execute(*args):
    pytest.fail("This run must not reach an evaluator")


async def test_agent_starts_before_grading_and_after_start_audit_commit(db, monkeypatch, agent_run):
    run_id = agent_run.id
    original = agent_run.run_config

    async def execute(session, context, run):
        assert not session.in_transaction()
        assert run.status == "running"
        assert run.started_at and context.config == original
        async with TestSession() as observer:
            stored = await observer.get_one(Run, run_id)
            assert stored.status == "running"
            assert stored.started_at == run.started_at
            assert stored.run_config == original
            assert await observer.scalar(
                select(AuditEvent.id).filter_by(
                    action="skill_evaluation.run_start", target_id=str(run_id)
                )
            )
        return run

    stub_agent(monkeypatch, execute)
    monkeypatch.setattr(runtime, "mark_grading", never_execute)
    monkeypatch.setattr(paid, "execute", never_execute)
    worker = SkillEvaluationWorker()
    assert await worker.run_once(db, run_id) is None
    assert await worker.run_once(db, run_id, kind="agent") is agent_run
    assert agent_run.status == "running"
    with pytest.raises(SkillEvaluationExecutionError, match="not queued"):
        await worker.run_once(db, run_id, kind="agent")


@pytest.mark.parametrize(
    "denial",
    [
        "missing_consent",
        "damaged_consent",
        "tenant",
        "org",
        "user",
        "kind",
        "membership",
        "company_off",
        "company_damaged",
        "revision",
        "emergency_stop",
        "global_off",
        "raw_exception",
    ],
)
async def test_agent_start_denied_without_exposing_details(
    db, agent_run, monkeypatch, denial, caplog
):
    ctx = unit_context(TEST_USER_ID)
    config = agent_run.run_config
    if denial == "missing_consent":
        agent_run.run_config = {k: v for k, v in config.items() if k != "command_consent"}
    elif denial == "damaged_consent":
        await db.execute(
            update(Run)
            .where(Run.id == agent_run.id)
            .values(run_config={**config, "command_consent": 1})
        )
    elif denial in {"tenant", "org", "user", "kind"}:
        agent_run.run_config = {**config, "quote": {**config["quote"], denial: str(uuid4())}}
    elif denial == "membership":
        member = await db.scalar(
            select(OrganizationMember).filter_by(org_id=ctx.org_id, user_id=ctx.user_id)
        )
        member.status = "removed"
    elif denial in {"company_off", "company_damaged", "revision"}:
        company = await db.get_one(Tenant, ctx.tenant_id)
        policy = {
            "company_off": {"enabled": False, "revision": 0},
            "company_damaged": {"enabled": "false", "revision": 0},
            "revision": {"enabled": True, "revision": 2},
        }[denial]
        company.settings = {**company.settings, "skill_agent_evaluation": policy}
    elif denial == "emergency_stop":
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
    elif denial == "global_off":
        monkeypatch.setattr(settings, "skill_evaluation_enabled", False)
    else:

        async def reject(*args):
            raise SkillEvaluationExecutionError("UNTRUSTED-ERROR-DETAIL")

        monkeypatch.setattr(runtime, "build_context", reject)
    await db.commit()
    stub_agent(monkeypatch, never_execute)
    monkeypatch.setattr(paid, "execute", never_execute)
    result = await SkillEvaluationWorker().run_once(db, agent_run.id, kind="agent")
    await db.commit()
    assert result is not None and result.status == "failed" and result.started_at is None
    assert result.error_message == "evaluation_changed"
    assert result.summary and result.summary["reason_code"] == "evaluation_changed"
    failure = await db.scalar(
        select(AuditEvent).filter_by(action="skill_evaluation.run_fail", target_id=str(result.id))
    )
    assert failure.event_metadata["reason_code"] == "evaluation_changed"
    assert "UNTRUSTED-ERROR-DETAIL" not in str(failure.event_metadata) + caplog.text
    assert not await db.scalar(
        select(AuditEvent.id).filter_by(
            action="skill_evaluation.run_start", target_id=str(result.id)
        )
    )


async def test_queued_cancellation_stays_cancelled(db, agent_run, monkeypatch):
    agent_run.status = "cancelled"
    await db.commit()
    stub_agent(monkeypatch, never_execute)
    result = await SkillEvaluationWorker().run_once(db, agent_run.id, kind="agent")
    assert result is agent_run and result is not None
    assert result.status == "cancelled" and result.started_at is None


async def test_feature_off_skips_worker_start_and_can_be_reenabled(monkeypatch):
    worker = SkillEvaluationWorker()
    monkeypatch.setattr(settings, "skill_evaluation_enabled", False)
    assert not await worker.start(TestSession)
    monkeypatch.setattr(settings, "skill_evaluation_enabled", True)
    try:
        assert await worker.start(TestSession)
    finally:
        await worker.stop()


async def test_agent_usage_never_records_a_skill_invocation(agent_run, monkeypatch):
    agent_run.status = "completed"
    agent_run.usage = {"tokens_in": 50, "tokens_out": 10}
    monkeypatch.setattr(runtime, "record_evaluation_usage_nonfatal", never_execute)
    await SkillEvaluationWorker()._record_usage_ledger_after_commit(
        agent_run, unit_context(TEST_USER_ID).tenant_id
    )


async def test_reconciliation_routes_agent_to_its_own_recovery(agent_run, db):
    agent_run.status = "running"
    await db.commit()
    assert await SkillEvaluationWorker().reconcile_stale_runs(TestSession) == 1
    await db.refresh(agent_run)
    assert agent_run.status == "failed"
    assert agent_run.summary["reason_code"] == "evaluation_interrupted"
    assert await SkillEvaluationWorker().reconcile_stale_runs(TestSession) == 0


@pytest.mark.parametrize("consent", ["paid_consent", "external_consent", "command_consent"])
async def test_withdrawal_while_preparing_cancels_before_start(monkeypatch, db, agent_run, consent):
    build = runtime.build_context

    async def withdraw(session, run):
        context = await build(session, run)
        await session.execute(
            update(Run)
            .where(Run.id == run.id)
            .values(run_config={**context.config, consent: False})
            .execution_options(synchronize_session=False)
        )
        return context

    monkeypatch.setattr(runtime, "build_context", withdraw)
    stub_agent(monkeypatch, never_execute)
    result = await SkillEvaluationWorker().run_once(db, agent_run.id, kind="agent")
    await db.commit()
    assert result is not None and result.status == "cancelled"
    assert result.started_at is None and result.completed_at
    assert result.cancellation_requested_at and result.cancellation_reason == "user_requested"
    assert result.summary and result.summary["reason_code"] == "cancelled"
    assert await db.scalar(
        select(AuditEvent.id).filter_by(
            action="skill_evaluation.run_cancel", target_id=str(result.id)
        )
    )
    assert not await db.scalar(
        select(AuditEvent.id).filter_by(
            action="skill_evaluation.run_start", target_id=str(result.id)
        )
    )


@pytest.mark.parametrize(
    "field",
    [
        "membership",
        "updated_skill",
        "runner_model",
        "runner_version",
        "skill_content_hash",
        "started_at",
    ],
)
async def test_agent_start_rechecks_authority_and_pins_after_preparation(
    db, agent_run, monkeypatch, field
):
    from app.models.skill_builder_session import utc_now_naive

    build = runtime.build_context

    async def change(session, run):
        context = await build(session, run)
        if field == "membership":
            assert isinstance(context.organization, OrgContext)
            stmt = (
                update(OrganizationMember)
                .filter_by(org_id=context.organization.org_id, user_id=run.user_id)
                .values(status="removed")
            )
        elif field == "updated_skill":
            stmt = update(Skill).where(Skill.id == run.skill_id).values(content_hash="changed")
        else:
            value = utc_now_naive() if field == "started_at" else "changed"
            stmt = update(Run).where(Run.id == run.id).values({field: value})
        await session.execute(stmt.execution_options(synchronize_session=False))
        return context

    monkeypatch.setattr(runtime, "build_context", change)
    stub_agent(monkeypatch, never_execute)
    result = await SkillEvaluationWorker().run_once(db, agent_run.id, kind="agent")
    await db.commit()
    assert result is not None and result.status == "failed"
    assert result.summary and result.summary["reason_code"] == "evaluation_changed"
    assert not await db.scalar(
        select(AuditEvent.id).filter_by(
            action="skill_evaluation.run_start", target_id=str(result.id)
        )
    )


async def test_company_reenable_requires_fresh_consent(db, agent_run, monkeypatch):
    from app.models.skill_evaluation import SkillEvaluationSet

    ctx = unit_context(TEST_USER_ID)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    worker = SkillEvaluationWorker()
    for enabled, revision in ((False, 1), (True, 2)):
        tenant.settings = {
            **tenant.settings,
            "skill_agent_evaluation": {"enabled": enabled, "revision": revision},
        }
        await db.commit()

    stub_agent(monkeypatch, never_execute)
    old = await worker.run_once(db, agent_run.id, kind="agent")
    await db.commit()
    assert old is not None and old.status == "failed" and old.started_at is None
    assert old.summary and old.summary["reason_code"] == "evaluation_changed"
    skill = await db.get_one(Skill, agent_run.skill_id)
    cases = await db.get_one(SkillEvaluationSet, agent_run.evaluation_set_id)
    replacement = await persist_agent(db, ctx, skill, cases, policy_revision=2)

    async def start(session, context, run):
        assert run.id == replacement.id
        assert context.config["quote"]["policy_revision"] == 2
        return run

    stub_agent(monkeypatch, start)
    result = await worker.run_once(db, replacement.id, kind="agent")
    assert result is not None and result.status == "running"
