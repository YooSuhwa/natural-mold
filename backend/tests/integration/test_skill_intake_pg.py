"""D scope tests reuse the disposable S0 PostgreSQL role pair."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.skill_intake import SkillInspection, SkillIntake
from app.models.user import User
from app.services.execution_contract.identity import Scope
from tests.integration.test_execution_contract import seed_company, set_scope

pytest_plugins = ["tests.integration.test_execution_contract"]


async def test_same_user_cannot_reuse_evidence_across_organizations(engines):
    owner, app = engines
    tenant, other, org, sibling, foreign, user, uid = [uuid4() for _ in range(7)]
    home = Scope(tenant, org)
    async with AsyncSession(owner) as db:
        await seed_company(db, tenant, org, sibling)
        await seed_company(db, other, foreign)
        db.add(User(id=user, email=f"{user}@example.test", name="tester"))
        await db.commit()
    async with AsyncSession(app) as db:
        expires = datetime.now(UTC) + timedelta(days=1)
        await set_scope(db, home)
        db.add(
            SkillIntake(
                id=uid,
                tenant_id=tenant,
                org_id=org,
                user_id=user,
                source="upload",
                source_ref={},
                content_hash="c" * 64,
                profile_digest="p" * 64,
                key="k" * 64,
                body_digest="b" * 64,
                state="inspecting",
                expires_at=expires,
            )
        )
        await db.commit()
        for scope in (Scope(tenant, sibling), Scope(other, foreign), Scope(tenant, None)):
            await set_scope(db, scope)
            assert not await db.scalar(select(SkillIntake).filter_by(id=uid))
            if scope.org_id:
                db.add(
                    SkillInspection(
                        tenant_id=scope.tenant_id,
                        org_id=scope.org_id,
                        user_id=user,
                        intake_id=uid,
                        content_hash="c" * 64,
                        profile_digest="p" * 64,
                        report_digest="d" * 64,
                        report={},
                        generation=1,
                        attempt=1,
                        fingerprint="a" * 64,
                        expires_at=expires,
                    )
                )
                with pytest.raises(IntegrityError):
                    await db.flush()
            await db.rollback()
        await set_scope(db, home)
        assert await db.scalar(select(SkillIntake).filter_by(id=uid))
