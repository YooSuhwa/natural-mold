from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.skill_evaluation_transfer import retire_evaluations
from app.config import settings
from app.database import tenant_session
from app.models.organization import Organization
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.user import User
from app.skills.intake.evaluation_trials import add_trial, owned_runs
from tests.integration.test_execution_contract import seed_company
from tests.integration.test_skill_evaluation_trial_resources_pg import _seed
from tests.integration.test_skill_evaluation_trial_resources_pg import (
    isolated_urls as isolated_urls,
)
from tests.integration.test_skill_evaluation_trial_resources_pg import pg_engines as pg_engines


@pytest.mark.parametrize("governor", [False, True])
async def test_owner_change_retires_private_payload_before_moving_in_one_transaction(
    pg_engines, monkeypatch, governor
):
    admin, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    sample, run_id = await _seed(admin)
    sessions = async_sessionmaker(app, expire_on_commit=False)
    owner = sample.ctx
    new = replace(owner, user_id=uuid4())
    actor = replace(owner, user_id=uuid4()) if governor else owner
    async with AsyncSession(admin) as db:
        db.add(User(id=new.user_id, name="New", email=f"{new.user_id}@example.test"))
        await db.commit()
    async with tenant_session(owner, maker=sessions) as db:
        trial = await add_trial(db, owner, run_id, case_index=0, repeat_index=0, arm="with_skill")
        assert trial is not None
        trial.record = {"private": "keep until transfer"}
        trial.status = "completed"
        await db.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(status="completed", summary={"pass_rate": 1.0})
        )
        await db.commit()
    move = update(Skill).where(Skill.id == sample.skill_id).values(user_id=new.user_id)
    async with tenant_session(actor, maker=sessions) as db:
        with pytest.raises(DBAPIError, match="private evaluation"):
            await db.execute(move)
        await db.rollback()
        skill = await db.get_one(Skill, sample.skill_id)
        await retire_evaluations(db, actor, skill)
        assert await db.scalar(text("SELECT current_setting('app.user_id')")) == str(actor.user_id)
        if governor:
            assert not await db.scalar(select(Trial.id))
        await db.execute(move)
        await db.rollback()
    async with tenant_session(owner, maker=sessions) as db:
        assert (await db.get_one(Trial, trial.id)).record == {"private": "keep until transfer"}
        config = (await db.get_one(Run, run_id)).run_config
        assert config and "payload_expired" not in config
    async with tenant_session(actor, maker=sessions) as db:
        await retire_evaluations(db, actor, await db.get_one(Skill, sample.skill_id))
        await db.execute(move)
        await db.commit()
    for ctx in (owner, new):
        async with tenant_session(ctx, maker=sessions) as db:
            assert await db.scalar(owned_runs(ctx).where(Run.id == run_id)) is None
            assert await db.get(Trial, trial.id) is None
    async with AsyncSession(admin) as db:
        saved = await db.get_one(Trial, trial.id)
        history = await db.get_one(Run, run_id)
        assert saved.user_id == history.user_id == owner.user_id
        assert saved.record is saved.files is saved.grade is None
        assert history.summary == {"pass_rate": 1.0}
    async with tenant_session(owner, maker=sessions) as db:
        db.add(Run(**sample.parent, kind="agent"))
        with pytest.raises(DBAPIError, match="invalid evaluation owner"):
            await db.flush()


@pytest.mark.parametrize("new_tenant", [False, True])
async def test_organization_change_never_reassigns_retired_agent_history(
    pg_engines, monkeypatch, new_tenant
):
    admin, app = pg_engines
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    sample, run_id = await _seed(admin)
    owner = sample.ctx
    target = replace(owner, org_id=uuid4(), tenant_id=uuid4() if new_tenant else owner.tenant_id)
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(admin) as db:
        if new_tenant:
            await seed_company(db, target.tenant_id, target.org_id)
        else:
            db.add(
                Organization(
                    id=target.org_id,
                    tenant_id=target.tenant_id,
                    name="Other",
                    slug=target.org_id.hex,
                )
            )
        await db.commit()
    move = (
        update(Skill)
        .where(Skill.id == sample.skill_id)
        .values(tenant_id=target.tenant_id, org_id=target.org_id)
    )
    async with AsyncSession(admin) as db:
        with pytest.raises(DBAPIError, match="private evaluation"):
            await db.execute(move)
        await db.rollback()
    async with tenant_session(owner, maker=sessions) as db:
        row = await add_trial(db, owner, run_id, case_index=0, repeat_index=0, arm="with_skill")
        assert row is not None
        row.record = {"private": "before retirement"}
        row.status = "completed"
        run = await db.get_one(Run, run_id)
        run.status = "completed"
        run.summary = {"pass_rate": 1.0}
        await db.commit()
        await retire_evaluations(db, owner, await db.get_one(Skill, sample.skill_id))
        await db.commit()
    async with AsyncSession(admin) as db:
        with pytest.raises(DBAPIError, match="private evaluation"):
            await db.execute(move)
        await db.rollback()
    async with tenant_session(owner, maker=sessions) as db:
        assert await db.scalar(owned_runs(owner).where(Run.id == run_id)) == run_id
        saved = await db.get_one(Trial, row.id)
        assert saved.record is None and saved.org_id == owner.org_id
        assert saved.tenant_id == owner.tenant_id
        assert (await db.get_one(Run, run_id)).summary == {"pass_rate": 1.0}
    async with tenant_session(target, maker=sessions) as db:
        assert await db.scalar(owned_runs(target).where(Run.id == run_id)) is None
        assert await db.get(Trial, row.id) is None
