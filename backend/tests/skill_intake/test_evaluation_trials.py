from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update

from app.models.execution_contract import Attempt, ExecutionRequest
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.services.execution_contract.evaluation import bind_evaluation, finish_evaluation
from app.services.execution_contract.identity import ContractError
from app.services.skill_evaluation_worker_state import build_context, load_run
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake.evaluation_trials import (
    add_trial,
    expired_results,
    kind_matches,
    payload_expired,
    trial_query,
    trial_scope,
)
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.mark.parametrize(
    ("kind", "config"),
    [
        ("answer", {"v": 2, "quote": {"kind": "agent"}}),
        ("agent", {"v": 2, "quote": {"kind": "answer"}}),
        ("agent", {"v": 2, "quote": {}}),
        ("agent", {"v": 2, "quote": []}),
        ("agent", {"v": 1, "quote": {"kind": "agent"}}),
    ],
)
async def test_quote_kind_must_match_before_loading_inputs_or_charging(db, job, kind, config):
    ctx, run = job
    run.kind = kind
    run.run_config = {**run.run_config, **config}
    await db.commit()
    reread = await load_run(db, run.id)
    assert reread and reread.kind == kind
    with pytest.raises(SkillEvaluationExecutionError, match="stale_evaluation"):
        await build_context(db, reread)
    with pytest.raises(ContractError, match="stale"):
        await bind_evaluation(db, ctx, run.id)
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(ExecutionRequest)) is None


async def test_legacy_answer_cancellation_closes_execution_contract(db, job):
    ctx, run = job
    assert kind_matches(run)
    actor = await bind_evaluation(db, ctx, run.id)
    await db.commit()
    run.status = "cancelled"
    await db.commit()
    await finish_evaluation(db, ctx, run.id)
    await db.commit()
    assert (await db.get_one(ExecutionRequest, actor.request_id)).state == "canceled"
    assert (await db.get_one(Run, run.id)).status == "cancelled"


async def test_retention_reuses_the_callers_database_for_owner_sessions(db, job, monkeypatch):
    from app import database
    from app.skills.intake import workflow

    def forbidden():
        raise AssertionError("retention must not open the default database")

    monkeypatch.setattr(database, "async_session", forbidden)
    _, run = job
    run.run_config = {"v": 2, "quote": {"prompt": "independent-5", "candidates": ["private"]}}
    run.status = "completed"
    run.summary = {"status": "proposal"}
    run.case_results = [{"input": "private"}]
    run.completed_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=31)
    await db.commit()
    await workflow.purge(db)
    await db.refresh(run)
    assert run.case_results is None
    assert run.run_config == {
        "v": 2,
        "quote": {"prompt": "independent-5"},
        "payload_expired": True,
    }


async def test_application_enforces_the_original_scope_and_parent_chain_without_rls(db, job):
    ctx, run = job
    slot = {"case_index": 0, "repeat_index": 0, "arm": "with_skill"}
    assert not await add_trial(db, ctx, run.id, **slot)
    run.kind = "agent"
    run.run_config = {"v": 2, "quote": {"kind": "agent"}}
    await db.commit()
    trial = await add_trial(db, ctx, run.id, **slot)
    assert trial and await db.scalar(trial_query(ctx, run.id)) == trial
    await db.commit()
    for other in (
        replace(ctx, user_id=uuid4()),
        replace(ctx, tenant_id=uuid4()),
        replace(ctx, org_id=uuid4()),
    ):
        assert await db.scalar(trial_query(other, run.id)) is None
        assert not await add_trial(db, other, run.id, **{**slot, "case_index": 1})
        assert not await db.scalar(
            update(Trial).where(trial_scope(other, run.id)).values(passed=True).returning(Trial.id)
        )
        assert not await db.scalar(
            delete(Trial).where(trial_scope(other, run.id)).returning(Trial.id)
        )
    assert not await db.scalar(trial_query(ctx, run.id, skill_id=uuid4()))
    assert not await db.scalar(trial_query(ctx, run.id, set_id=uuid4()))
    skill = await db.get_one(Skill, run.skill_id)
    skill.is_system = True
    await db.flush()
    assert not await db.scalar(trial_query(ctx, run.id))
    skill.is_system = False
    cases = await db.get_one(EvaluationSet, run.evaluation_set_id)
    cases.user_id = uuid4()
    await db.flush()
    assert not await db.scalar(trial_query(ctx, run.id))
    cases.user_id = ctx.user_id
    cases.skill_id = uuid4()
    await db.flush()
    assert not await db.scalar(trial_query(ctx, run.id))


def test_expiry_preserves_saved_legacy_answer_shapes_and_filters_new_reasons():
    run = Run(
        kind="answer",
        run_config={"v": 1},
        case_results=[{"case_index": 0, "selections": ["old"]}],
    )
    assert not payload_expired(run)
    assert expired_results(run)["case_results"] == run.case_results
    run.run_config = {"v": 2, "quote": {"prompt": "independent-4", "candidates": ["old"]}}
    run.case_results = [{"case_index": 0, "selections": ["old"], "label": "saved"}]
    values = expired_results(run)
    assert values["case_results"] == [{"case_index": 0, "label": "saved"}]
    assert values["run_config"]["quote"] == {"prompt": "independent-4"}
    run.run_config = {"v": 2, "quote": {"prompt": "independent-5"}}
    run.case_results = [
        {
            "case_index": 0,
            "with_skill": [{"passed": True, "reason": "private", "grader_feedback": "private"}],
            "without_skill": [{"passed": False, "reason": "private"}],
        }
    ]
    values = expired_results(run)
    assert values["case_results"] == [
        {"case_index": 0, "with_skill": [{"passed": True}], "without_skill": [{"passed": False}]}
    ]
