from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.config import settings
from app.database import SessionTenant, bind_tenant, platform_session, tenant_session
from app.migrations.org_authz_v1.rls_activation import set_rls
from app.models.audit_event import AuditEvent
from app.models.skill_evaluation import SkillEvaluationCaseFeedback as Feedback
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.spend_event import SpendEvent
from app.models.user import User
from app.skills.intake.evaluation_trials import (
    add_trial,
    bind_sandbox,
    cleanup_query,
    payload_expired,
    release_resource,
    reserve_resource,
    trial_query,
    trial_scope,
)
from app.skills.intake.maintenance import expire_evaluation_payloads
from tests.integration import test_execution_contract as s0
from tests.integration.test_execution_contract import seed_company
from tests.integration.test_skill_evaluation_trials_pg import Example

isolated_urls = s0.isolated_urls
pg_engines = s0.engines


async def _seed(owner):
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    sample = Example(ctx, uuid4(), uuid4())
    run_id = uuid4()
    async with AsyncSession(owner) as db:
        await seed_company(db, ctx.tenant_id, ctx.org_id, uuid4())
        db.add(User(id=ctx.user_id, name="Owner", email=f"{ctx.user_id}@example.test"))
        await db.flush()
        db.add(sample.skill())
        await db.flush()
        db.add(sample.cases())
        await db.flush()
        db.add(
            Run(
                **sample.parent,
                id=run_id,
                kind="agent",
                status="running",
                runner_version="moldy-agent-1",
                eval_schema_version=2,
                grader_prompt_version="independent-5",
                run_config={"v": 2, "quote": {"kind": "agent"}},
            )
        )
        await db.commit()
    return sample, run_id


@pytest.mark.parametrize("rls", [False, True])
async def test_trial_access_and_cleanup_use_the_original_owner_each_transaction(
    pg_engines, monkeypatch, rls
):
    owner, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", rls)
    sample, run_id = await _seed(owner)
    if not rls:
        async with owner.begin() as db:
            await db.run_sync(lambda connection: set_rls(connection, enabled=False))
    try:
        ctx = sample.ctx
        sessions = async_sessionmaker(app, expire_on_commit=False)
        file_key, sandbox_key = uuid4(), uuid4()
        async with tenant_session(SessionTenant(ctx.tenant_id, ctx.user_id), maker=sessions) as db:
            await bind_tenant(db, ctx)
            await db.commit()
            trial = await add_trial(
                db, ctx, run_id, case_index=49, repeat_index=2, arm="without_skill"
            )
            assert trial is not None and trial.status == "running" and trial.completed_at is None
            assert trial.passed is None and trial.cost_usd is None and trial.tokens_in is None
            await db.commit()
            assert await reserve_resource(
                db, ctx, run_id, trial.id, resource_type="workspace", resource_key=file_key
            )
            await db.commit()
            assert await reserve_resource(
                db, ctx, run_id, trial.id, resource_type="sandbox", resource_key=sandbox_key
            )
            await db.commit()
            assert not await bind_sandbox(db, ctx, run_id, sandbox_key, "/tmp/untrusted")
            assert not await bind_sandbox(db, ctx, run_id, file_key, "box")
            assert await bind_sandbox(db, ctx, run_id, sandbox_key, "box")
            assert not await bind_sandbox(db, ctx, run_id, sandbox_key, "changed")
            await db.commit()
            trial.cost_usd = Decimal("0.00000000")
            trial.tokens_in = 0
            await db.commit()
            assert await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id)) is True
            assert not await db.scalar(trial_query(ctx, run_id, skill_id=uuid4()))
            assert not await db.scalar(trial_query(ctx, run_id, set_id=uuid4()))
        for other in (
            replace(ctx, user_id=uuid4()),
            replace(ctx, tenant_id=uuid4()),
            replace(ctx, org_id=uuid4()),
        ):
            async with tenant_session(other, maker=sessions) as db:
                assert await db.scalar(trial_query(other, run_id)) is None
                assert await db.scalar(cleanup_query(other, run_id)) is None
                assert (
                    await add_trial(
                        db, other, run_id, case_index=0, repeat_index=0, arm="with_skill"
                    )
                    is None
                )
                assert not await db.scalar(
                    update(Trial)
                    .where(trial_scope(other, run_id))
                    .values(passed=True)
                    .returning(Trial.id)
                )
                assert not await db.scalar(
                    delete(Trial).where(trial_scope(other, run_id)).returning(Trial.id)
                )
                assert not await release_resource(db, other, run_id, sandbox_key)
        async with tenant_session(ctx, maker=sessions) as db:
            saved = await db.scalar(trial_query(ctx, run_id))
            assert saved and saved.cost_usd == Decimal("0.00000000") and saved.tokens_in == 0
            assert {
                c.resource_key: c.sandbox_id for c in await db.scalars(cleanup_query(ctx, run_id))
            } == {file_key: None, sandbox_key: "box"}
            await db.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(
                    status="cancelled",
                    cancellation_requested_at=datetime.now(UTC).replace(tzinfo=None),
                )
            )
            await db.commit()
            assert not await add_trial(
                db, ctx, run_id, case_index=0, repeat_index=0, arm="with_skill"
            )
            assert not await reserve_resource(
                db, ctx, run_id, trial.id, resource_type="sandbox", resource_key=uuid4()
            )
            assert await release_resource(db, ctx, run_id, sandbox_key)
            await db.commit()
            assert await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id)) is True
            assert await release_resource(db, ctx, run_id, file_key)
            await db.commit()
            assert await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id)) is False
            assert not await db.scalar(cleanup_query(ctx, run_id))
    finally:
        if not rls:
            async with owner.begin() as db:
                await db.run_sync(lambda connection: set_rls(connection, enabled=True))


async def test_expire_owner_payloads_atomically_at_utc_boundary_and_keep_evidence(
    pg_engines, monkeypatch
):
    owner, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    sample, run_id = await _seed(owner)
    ctx = sample.ctx
    sessions = async_sessionmaker(app, expire_on_commit=False)
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    finished = (now - timedelta(days=30)).replace(tzinfo=None)
    previous = now - timedelta(microseconds=1)
    event_id = uuid4()
    receipt = {"event_id": str(event_id), "slot": "agent/2/0/with_skill/0", "tokens_in": 150}
    async with tenant_session(ctx, maker=sessions) as db:
        trial = await add_trial(db, ctx, run_id, case_index=2, repeat_index=0, arm="with_skill")
        assert trial
        trial.record = {"steps": [{"private": "history"}]}
        trial.files = [{"name": "private.txt"}]
        trial.grade = {"reason": "private"}
        trial.scores = {"goal_met": 1, "security_passed": True, "message": "private"}
        trial.checks = [
            {"check_index": 0, "passed": True, "applicable": True, "path": "private.txt"}
        ]
        trial.cost_usd = Decimal("0.01234567")
        trial.status = "completed"
        trial.passed = True
        trial.completed_at = finished
        db.add(
            Feedback(
                user_id=ctx.user_id, run_id=run_id, verdict="agree", case_index=2, comment="keep"
            )
        )
        run = await db.get_one(Run, run_id)
        run.status, run.completed_at = "completed", finished
        run.summary = {"pass_rate": 1.0, "reason_code": "unsafe", "details": "private"}
        run.case_results = [{"case_index": 2, "answer": "private", "with_skill_pass_rate": 1.0}]
        run.usage = {"exact_cost_usd": "0.01234567", "tokens_in": 150, "events": [receipt]}
        db.add(
            SpendEvent(
                **sample.scope,
                event_id=event_id,
                settled_at=finished.replace(tzinfo=UTC),
                spent_on=finished.date(),
                tokens_in=150,
                tokens_out=30,
                cost_usd=trial.cost_usd,
                request_count=1,
            )
        )
        db.add(
            AuditEvent(
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                owner_user_id=ctx.user_id,
                actor_type="system",
                action="skill_evaluation.run_complete",
                target_type="skill_evaluation_run",
                target_id=str(run_id),
                outcome="success",
                event_metadata={"reason_code": "unsafe"},
            )
        )
        assert not payload_expired(run, at=previous)
        assert payload_expired(run, at=now)
        answer = Run(
            **sample.parent,
            kind="answer",
            status="completed",
            completed_at=finished,
            grader_prompt_version="independent-5",
            eval_schema_version=2,
            run_config={
                "v": 2,
                "quote": {"prompt": "independent-5", "candidates": [{"name": "private"}]},
            },
            case_results=[
                {
                    "case_index": 2,
                    "with_skill": [{"goal_met": 1, "reason": "private"}],
                    "without_skill": [{"goal_met": 0, "reason": "private"}],
                }
            ],
        )
        db.add(answer)
        await db.commit()

    async def independent_evidence():
        async with tenant_session(ctx, maker=sessions) as db:
            cases = await db.get_one(EvaluationSet, sample.set_id)
            spend = await db.get_one(SpendEvent, (ctx.tenant_id, event_id))
            audit = (
                await db.scalars(select(AuditEvent).where(AuditEvent.target_id == str(run_id)))
            ).one()
            feedback = (await db.scalars(select(Feedback).where(Feedback.run_id == run_id))).one()
            return (
                cases.evals,
                feedback.case_index,
                feedback.comment,
                audit.id,
                audit.event_metadata,
                spend.event_id,
                spend.settled_at,
                spend.tokens_in,
                spend.tokens_out,
                spend.cost_usd,
            )

    before = await independent_evidence()

    async def sweep(at):
        async with platform_session("scheduler.retention_gc", maker=sessions) as db:
            await expire_evaluation_payloads(db, at)
            await db.commit()

    await sweep(previous)
    async with tenant_session(ctx, maker=sessions) as db:
        assert (await db.get_one(Trial, trial.id)).record
        assert "payload_expired" not in ((await db.get_one(Run, run_id)).run_config or {})
    from app.skills.intake import maintenance

    erase = maintenance.erase_run_payload

    async def interrupt(db, context, row):
        await erase(db, context, row)
        if row.id == run_id:
            await db.flush()
            raise RuntimeError("worker interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(maintenance, "erase_run_payload", interrupt)
        with pytest.raises(RuntimeError, match="worker interrupted"):
            await sweep(now)
    async with tenant_session(ctx, maker=sessions) as db:
        assert (await db.get_one(Trial, trial.id)).record
        assert "payload_expired" not in ((await db.get_one(Run, run_id)).run_config or {})
    await sweep(now)
    await sweep(now)
    assert await independent_evidence() == before
    async with tenant_session(ctx, maker=sessions) as db:
        row = await db.get_one(Trial, trial.id)
        assert row.record is row.grade is row.files is None
        assert (
            await db.scalar(
                select(Trial.id).where(
                    Trial.id == trial.id,
                    Trial.record.is_(None),
                    Trial.grade.is_(None),
                    Trial.files.is_(None),
                )
            )
            == trial.id
        )
        assert row.scores == {"goal_met": 1, "security_passed": True}
        assert row.checks == [{"check_index": 0, "passed": True, "applicable": True}]
        assert row.cost_usd == Decimal("0.01234567")
        saved = await db.get_one(Run, run_id)
        assert saved.run_config and saved.run_config["payload_expired"] is True
        assert saved.summary == {"pass_rate": 1.0, "reason_code": "unsafe"}
        assert saved.case_results == [{"case_index": 2, "with_skill_pass_rate": 1.0}]
        assert saved.usage == {
            "exact_cost_usd": "0.01234567",
            "tokens_in": 150,
            "events": [receipt],
        }
        assert await db.scalar(select(Feedback.comment).where(Feedback.run_id == run_id)) == "keep"
        text = await db.get_one(Run, answer.id)
        assert text.run_config == {
            "v": 2,
            "quote": {"prompt": "independent-5"},
            "payload_expired": True,
        }
        assert text.case_results == [
            {"case_index": 2, "with_skill": [{"goal_met": 1}], "without_skill": [{"goal_met": 0}]}
        ]
