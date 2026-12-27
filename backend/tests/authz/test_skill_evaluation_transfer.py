import pytest
from sqlalchemy import select

from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.skills.intake.evaluation_trials import add_trial, owned_runs
from tests.authz.e01_support import OTHER_USER_ID, TEST_USER_ID, add_skill, base, seed
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession


@pytest.mark.parametrize("state", ["running", "grading", "cleanup_pending", "queued"])
async def test_skill_transfer_blocks_unsettled_work_and_closes_queued_evaluations(
    db, client, state
):
    await seed(db)
    skill = await add_skill(db, owner=TEST_USER_ID, slug="transfer")
    cases = EvaluationSet(user_id=TEST_USER_ID, skill_id=skill.id, name="Example", evals=[])
    db.add(cases)
    await db.flush()
    fields = {"skill_id": skill.id, "evaluation_set_id": cases.id, "user_id": TEST_USER_ID}
    answer = Run(**fields, status="completed", summary={"pass_rate": 0.5}, run_config={"v": 1})
    agent = Run(
        **fields,
        kind="agent",
        status="running",
        run_config={"v": 2, "quote": {"kind": "agent"}},
    )
    db.add_all([answer, agent])
    await db.flush()
    owner = unit_context(TEST_USER_ID)
    trial = await add_trial(db, owner, agent.id, case_index=0, repeat_index=0, arm="with_skill")
    assert trial
    trial.record = {"private": "saved"}
    if state == "cleanup_pending":
        agent.status = "cancelled"
        agent.cleanup_pending = True
    elif state == "queued":
        agent.status = trial.status = "completed"
        pending = Run(**fields, kind="agent", run_config=agent.run_config)
        db.add(pending)
    else:
        agent.status = state
    await db.commit()
    response = await client.post(
        f"{base('skill', skill.id)}/transfer", json={"new_owner_id": str(OTHER_USER_ID)}
    )
    async with TestSession() as check:
        saved = await check.get_one(Trial, trial.id)
        stored = await check.get_one(Skill, skill.id)
        if state != "queued":
            assert response.status_code == 409, response.text
            assert response.json()["error"]["code"] == "transfer_blocked"
            assert stored.user_id == TEST_USER_ID
            assert saved.record == {"private": "saved"}
            return
        assert response.status_code == 200, response.text
        assert stored.user_id == OTHER_USER_ID
        assert saved.user_id == TEST_USER_ID and saved.record is None
        assert await check.scalar(owned_runs(unit_context(OTHER_USER_ID))) is None
        assert await check.scalar(owned_runs(owner)) is None
        assert (await check.get_one(Run, agent.id)).user_id == TEST_USER_ID
        assert (await check.get_one(Run, answer.id)).summary == {"pass_rate": 0.5}
        assert await check.scalar(
            select(Run.id).where(
                Run.skill_id == skill.id, Run.status == "cancelled", Run.completed_at.is_not(None)
            )
        )
