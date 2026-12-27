import pytest
from sqlalchemy import text

from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.services.skill_evaluation_worker_state import build_context, load_run
from app.services.skill_evaluation_worker_tenants import company_session, queued_evaluations
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake.evaluation_trials import add_trial, trial_query
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.skill_intake import test_agent_materials as materials
from tests.test_skill_evaluation_dispatch import persist_agent


async def test_answer_only_text_skill_cannot_be_relabelled_for_agent_execution(lane):
    _, answer_id = await lane.queue()
    async with TestSession() as db:
        answer = await db.get_one(Run, answer_id)
        config = answer.run_config
        assert config
        quote = config["quote"]
        assert isinstance(quote, dict)
        agent = Run(
            skill_id=answer.skill_id,
            user_id=answer.user_id,
            evaluation_set_id=answer.evaluation_set_id,
            skill_version=answer.skill_version,
            skill_content_hash=answer.skill_content_hash,
            kind="agent",
            runner_version="moldy-agent-1",
            eval_schema_version=2,
            grader_prompt_version="independent-5",
            run_config={**config, "quote": {**quote, "kind": "agent"}},
        )
        db.add(agent)
        await db.commit()
    async with company_session(TEST_TENANT_ID, TEST_USER_ID, maker=lane.sessions) as db:
        parent = await load_run(db, agent.id)
        assert parent and parent.kind == "agent"
        with pytest.raises(SkillEvaluationExecutionError, match="skill_held"):
            await build_context(db, parent)
    assert not lane.calls


async def test_worker_commits_retain_the_authorized_trial_owner_and_org(
    lane, monkeypatch, tmp_path
):
    _, answer_id = await lane.queue()
    monkeypatch.setattr(materials, "KEY", {"Idempotency-Key": "worker-scope-package"})
    async with TestSession() as db:
        installed = await materials.install(
            db, lane.client, monkeypatch, tmp_path, materials.BUNDLE
        )
        agent = await persist_agent(db, *installed)
        agent.eval_schema_version = 2
        await db.commit()
    assert [r.id for r in await queued_evaluations(10, lane.sessions)] == [answer_id]
    assert [r.id for r in await queued_evaluations(10, lane.sessions, kind="agent")] == [agent.id]
    owner = unit_context(TEST_USER_ID)
    async with company_session(TEST_TENANT_ID, TEST_USER_ID, maker=lane.sessions) as db:
        parent = await load_run(db, agent.id)
        assert parent and parent.kind == "agent"
        context = await build_context(db, parent)
        assert context.organization == owner
        assert context.skill_id == installed[1].id and context.evaluation_set_id == installed[2].id
        assert context.config == agent.run_config
        parent.status = "running"
        await db.commit()
        assert await db.scalar(text("SELECT current_setting('app.org_id',true)")) == str(
            owner.org_id
        )
        trial = await add_trial(db, owner, agent.id, case_index=0, repeat_index=0, arm="with_skill")
        assert trial and trial.user_id == owner.user_id
        await db.commit()
        assert await db.scalar(trial_query(owner, agent.id)) == trial
        assert not lane.calls
