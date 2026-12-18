from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.skill_execution import SkillPolicySnapshot, SkillProfile
from app.services.execution_contract.identity import Scope
from tests.integration.test_execution_contract import (  # noqa: F401
    engines as pg_engines,
)
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_execution_contract import (
    seed_chat,
    set_scope,
)


async def test_catalog_is_read_only_and_snapshots_are_organization_scoped(pg_engines):  # noqa: F811
    owner, app = pg_engines
    tenant, org, other, profile_id, conversation = [uuid4() for _ in range(5)]
    attrs = {
        "source_item_id": uuid4(),
        "source_version_id": uuid4(),
        "distribution_sha256": "a" * 64,
        "installed_sha256": "b" * 64,
        "hash_version": 1,
        "spec": {"adapter": "studio"},
        "state": "active",
    }
    async with AsyncSession(owner) as db:
        db.add(SkillProfile(**attrs, profile_id=profile_id))
        await db.commit()
    async with AsyncSession(app) as db:
        assert not await db.scalar(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        assert await db.scalar(
            text(
                "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                "WHERE oid = 'skill_execution_profiles'::regclass"
            )
        )
        definition = select(SkillProfile.spec).filter_by(profile_id=profile_id)
        assert await db.scalar(definition) is None
        await db.execute(text("SELECT set_config('app.scope', 'identity', true)"))
        assert await db.scalar(definition) is None
        await db.rollback()
        await db.execute(text("SELECT set_config('app.scope', 'platform', true)"))
        assert (
            await db.scalar(
                update(SkillProfile)
                .where(SkillProfile.profile_id == profile_id)
                .values(state="retired")
                .returning(SkillProfile.profile_id)
            )
            == profile_id
        )
        await db.rollback()
        await set_scope(db, Scope(uuid4(), uuid4()))
        assert await db.scalar(definition) == attrs["spec"]
        assert not await db.scalar(
            update(SkillProfile)
            .where(SkillProfile.profile_id == profile_id)
            .values(state="retired")
            .returning(SkillProfile.profile_id)
        )
        await db.rollback()
        assert await db.scalar(definition) is None
        await set_scope(db, Scope(tenant, org))
        assert await db.get(SkillProfile, profile_id)
        assert not await db.scalar(
            delete(SkillProfile)
            .where(SkillProfile.profile_id == profile_id)
            .returning(SkillProfile.profile_id)
        )
        await db.rollback()
        await set_scope(db, Scope(tenant, org))
        db.add(SkillProfile(**{**attrs, "source_version_id": uuid4()}))
        with pytest.raises(DBAPIError) as failure:
            await db.flush()
        assert getattr(failure.value.orig, "sqlstate", None) == "42501"
        await db.rollback()
        await set_scope(db, Scope(tenant, org))
        db.add(
            SkillPolicySnapshot(
                tenant_id=tenant,
                org_id=org,
                user_id=uuid4(),
                conversation_id=conversation,
                agent_id=uuid4(),
                policy_version="1",
                origin="default",
                rules_digest="a" * 64,
                permissions_digest="b" * 64,
            )
        )
        await db.commit()
        for scope in [Scope(tenant, other), Scope(uuid4(), org), Scope(tenant, org)]:
            await set_scope(db, scope)
            found = await db.scalar(
                select(SkillPolicySnapshot.snapshot_id).filter_by(conversation_id=conversation)
            )
            assert bool(found) == (scope == Scope(tenant, org))
            await db.rollback()
    async with AsyncSession(owner) as db:
        await db.execute(
            delete(SkillPolicySnapshot).where(SkillPolicySnapshot.conversation_id == conversation)
        )
        await db.execute(delete(SkillProfile).where(SkillProfile.profile_id == profile_id))
        await db.commit()


async def test_image_worker_handoff_under_rls(pg_engines, monkeypatch):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.authz.org_context import OrgContext
    from app.chat_recovery import fence
    from app.config import settings
    from app.database import tenant_session
    from app.models.execution_contract import Participant
    from app.models.organization import Tenant
    from app.services import conversation_run_queue_service as queue
    from app.services.conversation_run_state import transition_run
    from tests.execution_contract.test_skill_handoff import verify_takeover

    owner, app = pg_engines
    previous = None
    for _ in range(2):
        ctx = OrgContext(uuid4(), uuid4(), uuid4())
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
        monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
        sessions = async_sessionmaker(app, expire_on_commit=False)
        monkeypatch.setattr(fence, "async_session", sessions)
        async with AsyncSession(owner) as db:
            cid, _ = await seed_chat(db, ctx)
            tenant = await db.get_one(Tenant, ctx.tenant_id)
            tenant.settings = {
                **(tenant.settings or {}),
                "skill_verified_since": "2000-01-01T00:00:00+00:00",
                "runtime_capabilities": {"skill_approvals": "verified"},
            }
            await db.commit()
        async with tenant_session(ctx, maker=sessions) as db:
            await queue.enqueue_input(
                db,
                conversation_id=cid,
                context=ctx,
                client_request_id="handoff",
                source="chat",
                input_payload={"messages": [{"role": "user", "content": "test"}]},
                attachment_ids=[],
                checkpoint_id=None,
                priority=0,
            )
            await db.commit()
            bound = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
            assert bound
            await transition_run(db, bound.run, "running", worker_instance_id="original")
            fence.claim_run_owner(bound.run, "original")
            await db.commit()
            actor = (await db.scalars(select(Participant).filter_by(run_id=bound.run.id))).one()
            previous = await verify_takeover(
                db, monkeypatch, bound.run, actor, other_receipt=previous
            )
