from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.config import settings
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.skills.intake import agent_resources as resources
from app.skills.intake.agent_workspace import TrialWorkspace
from app.skills.intake.evaluation_trials import add_trial, cleanup_query
from tests.conftest import TestSession
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.fixture
async def running(db, job, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    ctx, run = job
    run.kind = "agent"
    run.run_config = {"v": 2, "quote": {"kind": "agent"}}
    await db.commit()
    ids = []
    for arm in ("with_skill", "without_skill"):
        trial = await add_trial(db, ctx, run.id, case_index=0, repeat_index=0, arm=arm)
        assert trial
        ids.append(trial.id)
    await db.commit()
    return ctx, run.id, ids[0], ids[1]


async def _authorize(_argv):
    pass


async def test_registered_workspace_is_the_only_one_removed(db, running, tmp_path, monkeypatch):
    ctx, run_id, trial_id, sibling = running
    assert await resources.reserve_workspace(db, ctx, run_id, trial_id)
    assert not db.in_transaction()
    async with TestSession() as observer:
        item = (await observer.scalars(cleanup_query(ctx, run_id))).one()
        assert item.resource_key == item.trial_id == trial_id
        assert item.resource_type == "workspace"
        assert (await observer.get_one(Run, run_id)).cleanup_pending
    root = tmp_path / "skill-evaluation-runs" / str(run_id)
    for target in (trial_id, sibling):
        TrialWorkspace.open(
            run_id=run_id,
            trial_id=target,
            slug="demo",
            scripts=(),
            skill=(),
            inputs=(("test.txt", b"example"),),
        )

    def unavailable(*_args):
        raise OSError("cleanup unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(resources, "cleanup_workspace", unavailable)
        assert not await resources.cleanup_run(db, ctx, run_id)
    assert (root / str(trial_id)).exists()
    assert await resources.cleanup_run(db, ctx, run_id)
    assert not (root / str(trial_id)).exists()
    assert (root / str(sibling)).exists()
    assert not db.in_transaction()
    assert not await db.scalar(cleanup_query(ctx, run_id))
    assert not (await db.get_one(Run, run_id)).cleanup_pending


async def test_each_sandbox_hook_only_releases_its_reserved_resource(db, running):
    ctx, run_id, trial_id, sibling = running
    one = resources.sandbox_hooks(db, ctx, run_id, trial_id, _authorize)
    other = resources.sandbox_hooks(db, ctx, run_id, sibling, _authorize)
    key = uuid4()
    assert await one.reserve(key)
    assert not db.in_transaction()
    assert not await other.bind(key, "other")
    assert not await other.release(key)
    assert await one.bind(key, "sandbox")
    assert not db.in_transaction()
    async with TestSession() as observer:
        item = (await observer.scalars(cleanup_query(ctx, run_id))).one()
        assert item.sandbox_id == "sandbox" and item.resource_key == key
    assert await one.release(key)
    assert not db.in_transaction()
    assert not await one.release(key)
    assert await resources.reserve_workspace(db, ctx, run_id, trial_id)
    assert await resources.release_workspace(db, ctx, run_id, trial_id)
    assert not await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id))


async def test_workspace_release_does_not_hide_its_outstanding_sandbox(db, running):
    ctx, run_id, trial_id, sibling = running
    hooks = resources.sandbox_hooks(db, ctx, run_id, trial_id, _authorize)
    assert await resources.reserve_workspace(db, ctx, run_id, trial_id)
    assert await resources.reserve_workspace(db, ctx, run_id, sibling)
    key = uuid4()
    assert await hooks.reserve(key)
    assert await resources.release_workspace(db, ctx, run_id, sibling)
    assert not await resources.release_workspace(db, ctx, run_id, trial_id)
    assert not db.in_transaction()
    async with TestSession() as observer:
        pending = (await observer.scalars(cleanup_query(ctx, run_id))).one()
        assert pending.resource_type == "sandbox" and pending.resource_key == key
        assert (await observer.get_one(Run, run_id)).cleanup_pending
    assert await hooks.release(key)
    assert not await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id))


async def test_uncertain_create_is_retained_until_deadline_or_observed_absence(
    db, running, monkeypatch
):
    ctx, run_id, trial_id, _ = running
    key = uuid4()
    hooks = resources.sandbox_hooks(db, ctx, run_id, trial_id, _authorize)
    assert await hooks.reserve(key)

    async def absent(run, trial, token, provider, *, require_match):
        assert not db.in_transaction()
        assert (run, trial, token, provider) == (run_id, trial_id, key, None)
        return not require_match

    monkeypatch.setattr(resources, "cleanup_evaluation_sandbox", absent)
    assert not await resources.cleanup_run(db, ctx, run_id)
    assert await db.scalar(select(Run.cleanup_pending).where(Run.id == run_id))
    await db.execute(
        update(Cleanup)
        .where(Cleanup.resource_key == key)
        .values(created_at=utc_now_naive() - timedelta(minutes=10))
    )
    await db.commit()
    assert await resources.cleanup_run(db, ctx, run_id)
    assert not await db.scalar(cleanup_query(ctx, run_id))
