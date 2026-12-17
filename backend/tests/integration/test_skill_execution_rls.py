from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.skill_execution import SkillPolicySnapshot, SkillProfile
from app.services.execution_contract.identity import Scope
from tests.integration.test_execution_contract import (  # noqa: F401
    engines as pg_engines,
)
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_execution_contract import (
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
