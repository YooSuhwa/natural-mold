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
from tests.integration import test_execution_contract as s0
from tests.integration.test_execution_contract import seed_company, set_scope

isolated_urls = s0.isolated_urls
pg_engines = s0.engines


async def test_same_user_cannot_reuse_evidence_across_organizations(pg_engines):
    owner, app = pg_engines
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


async def test_platform_evidence_private_catalog_summary_read_only(pg_engines):
    from sqlalchemy import delete, text

    from app.models.marketplace import MarketplaceItem, MarketplaceVersion
    from app.models.skill_intake import PlatformSkillInspection, SkillCatalogVerdict

    owner, app = pg_engines
    tenant, org, item_id, version_id, inspection_id = (uuid4() for _ in range(5))
    async with AsyncSession(owner) as db:
        await seed_company(db, tenant, org)
        await db.commit()
    async with AsyncSession(app) as db:
        await db.execute(text("SELECT set_config('app.scope','platform',true)"))
        db.add(
            MarketplaceItem(
                id=item_id,
                resource_type="skill",
                name="sample",
                slug=str(item_id),
                visibility="system",
                status="published",
                is_system=True,
            )
        )
        await db.flush()
        db.add(
            MarketplaceVersion(
                id=version_id,
                item_id=item_id,
                version_label="1",
                version_number=1,
                resource_type="skill",
                payload_kind="skill_package",
                content_hash="b" * 64,
            )
        )
        db.add(
            PlatformSkillInspection(
                id=inspection_id,
                version_id=version_id,
                fingerprint="a" * 64,
                content_hash="b" * 64,
                report={"internal": True},
                report_digest="f" * 64,
            )
        )
        await db.flush()
        db.add(
            SkillCatalogVerdict(
                version_id=version_id,
                inspection_id=inspection_id,
                fingerprint="a" * 64,
                content_hash="b" * 64,
                profile_digest="c" * 64,
                status="held",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        await db.commit()
    async with AsyncSession(app) as db:
        await set_scope(db, Scope(tenant, org))
        assert not await db.get(PlatformSkillInspection, inspection_id)
        verdict = await db.get(SkillCatalogVerdict, version_id)
        assert verdict and verdict.status == "held"
        denied = await db.scalar(
            delete(SkillCatalogVerdict)
            .where(SkillCatalogVerdict.version_id == version_id)
            .returning(SkillCatalogVerdict.version_id)
        )
        assert not denied
