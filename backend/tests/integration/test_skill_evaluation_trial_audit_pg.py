import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.database import tenant_session
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.memory import MemoryProposal, MemoryRecallRun, MemoryRecord
from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
from app.models.skill_usage_event import SkillUsageEvent
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake.agent_materials import AgentMaterials
from app.skills.intake.agent_trial import evaluate_trial
from app.skills.intake.evaluation_trials import add_trial, cleanup_query
from tests.integration.test_skill_evaluation_trial_resources_pg import _seed
from tests.integration.test_skill_evaluation_trial_resources_pg import (
    isolated_urls as isolated_urls,
)
from tests.integration.test_skill_evaluation_trial_resources_pg import pg_engines as pg_engines
from tests.skill_intake.agent_trial_fixture import (
    _ANSWER,
    _COMMAND,
    _SCRIPT,
    _SECRET,
    _model,
    _sandbox,
)


async def test_trial_audits_commit_in_the_callers_database_without_chat_side_effects(
    pg_engines, monkeypatch, tmp_path
):
    owner, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "data_root", tmp_path)
    sample, run_id = await _seed(owner)
    ctx, slug = sample.ctx, sample.skill_id.hex
    slot = {"case_index": 0, "repeat_index": 0, "arm": "with_skill"}
    config = {"v": 2, "quote": {"kind": "agent", "timeout": 3600, "trials": [slot]}}
    case = {
        "input": "매출을 합산해 주세요.",
        "checks": [{"type": "command_succeeded", "script": _SCRIPT}],
    }
    async with AsyncSession(owner) as admin:
        run = await admin.get_one(SkillEvaluationRun, run_id)
        run.run_config = config
        evaluation_set = await admin.get_one(SkillEvaluationSet, sample.set_id)
        evaluation_set.evals = [case]
        await admin.commit()
    descriptor = SkillRuntimeDescriptor(
        id=sample.skill_id,
        slug=slug,
        name="매출",
        description="매출 합산",
        original_storage_path=tmp_path / "source",
        runtime_storage_path=tmp_path / "source",
    )
    runtime = SkillToolContext(
        thread_id=str(run_id),
        run_id=str(run_id),
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        runtime_root=tmp_path,
        output_dir=tmp_path / "out",
        descriptors={slug: descriptor},
        audit_kind="skill_evaluation",
        requires_sandbox=True,
    )
    context = SkillEvaluationContext(
        run_id=run_id,
        skill_id=sample.skill_id,
        evaluation_set_id=sample.set_id,
        skill_version=None,
        skill_content_hash=None,
        evals=[case],
        runtime_context=runtime,
        organization=ctx,
        config=config,
    )
    materials = AgentMaterials(
        slug, "source", (_SCRIPT,), (("SKILL.md", b"Guide"), (_SCRIPT, b"pass")), ((0, ()),)
    )
    _model(monkeypatch, _COMMAND, _ANSWER)
    _sandbox(monkeypatch)
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with tenant_session(ctx, maker=sessions) as db:
        trial = await add_trial(db, ctx, run_id, **slot)
        assert trial
        trial_id = trial.id
        await db.commit()
        result = await evaluate_trial(
            db,
            context,
            started_at=datetime.now(UTC),
            deadline=asyncio.get_running_loop().time() + 600,
            materials=materials,
            trial=trial,
        )
        assert not db.in_transaction()
        assert result.values["passed"] is True and result.values["command_count"] == 1
        assert not await db.scalar(cleanup_query(ctx, run_id))

    async with AsyncSession(owner) as inspect:
        audit = (
            await inspect.execute(
                select(AuditEvent).where(
                    AuditEvent.run_id == str(run_id),
                    AuditEvent.action == "skill_security.sandbox_run",
                )
            )
        ).scalar_one()
        assert (audit.tenant_id, audit.org_id, audit.actor_user_id) == (
            ctx.tenant_id,
            ctx.org_id,
            ctx.user_id,
        )
        assert audit.target_type == "skill" and audit.target_id == str(sample.skill_id)
        assert audit.outcome == "success"
        assert audit.event_metadata and audit.event_metadata["kind"] == "skill_evaluation.agent"
        assert audit.event_metadata["trial_id"] == str(trial_id)
        assert "thread_id" not in audit.event_metadata
        assert "conversation_id" not in audit.event_metadata
        assert _SECRET not in str(audit.event_metadata)
        for model in (
            Agent,
            Conversation,
            ConversationRun,
            MemoryRecord,
            MemoryProposal,
            MemoryRecallRun,
            SkillUsageEvent,
        ):
            assert (
                await inspect.scalar(select(model.user_id).where(model.user_id == ctx.user_id))
                is None
            ), model.__name__
