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


async def test_retention_keeps_saved_sets_costs_and_legacy_results(pg_engines):
    from sqlalchemy import text

    from app.models.skill import Skill
    from app.models.skill_evaluation import SkillEvaluationRun, SkillEvaluationSet
    from app.skills.intake.workflow import purge

    owner, app = pg_engines
    tenant, org, uid, skill_id, set_id = (uuid4() for _ in range(5))
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=31)
    original = [{"case_index": 0, "selections": [{"chosen": "memo"}], "pass_rate": 1}]
    async with AsyncSession(owner) as db:
        await seed_company(db, tenant, org)
        db.add(User(id=uid, email=f"{uid}@example.test", name="tester"))
        await db.flush()
        db.add(
            Skill(id=skill_id, user_id=uid, tenant_id=tenant, org_id=org, name="Memo", slug="memo")
        )
        await db.flush()
        db.add(
            SkillEvaluationSet(
                id=set_id,
                user_id=uid,
                skill_id=skill_id,
                name="retained",
                evals=[{"input": "saved"}],
            )
        )
        await db.flush()
        for version, status in ((1, "completed"), (2, "completed"), (2, "running")):
            db.add(
                SkillEvaluationRun(
                    evaluation_set_id=set_id,
                    user_id=uid,
                    skill_id=skill_id,
                    status=status,
                    eval_schema_version=version,
                    run_config={"v": version, "quote": {"candidates": [{"slug": "memo"}]}},
                    case_results=original,
                    usage={"model_calls": 3},
                    created_at=old,
                    completed_at=old if status == "completed" else None,
                )
            )
        await db.commit()
    async with AsyncSession(app) as db:
        for _ in range(2):
            await db.execute(text("SELECT set_config('app.scope','platform',true)"))
            await purge(db)
    async with AsyncSession(owner) as db:
        assert (await db.get_one(SkillEvaluationSet, set_id)).evals == [{"input": "saved"}]
        runs = (
            await db.scalars(select(SkillEvaluationRun).filter_by(evaluation_set_id=set_id))
        ).all()
        assert len(runs) == 3
        for run in runs:
            assert run.usage == {"model_calls": 3}
            if run.eval_schema_version == 2 and run.status == "completed":
                assert run.case_results == [{"case_index": 0, "pass_rate": 1}]
                assert run.run_config and run.run_config["payload_expired"] is True
            else:
                assert run.case_results == original


@pytest.fixture
async def github_stores(pg_engines, monkeypatch):
    from sqlalchemy import delete

    from app import database
    from app.config import settings
    from app.models.skill_intake import GitHubRequestWindow

    owner, _ = pg_engines
    async with owner.begin() as conn:
        await conn.execute(delete(GitHubRequestWindow))
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(database, "_guardrail_metadata_engines", {})
    try:
        yield database._guardrail_metadata_engines
    finally:
        for reader in database._guardrail_metadata_engines.values():
            await reader.dispose()


async def test_shared_github_budget_survives_reconnect_and_expires(
    pg_engines, github_stores, monkeypatch
):
    import asyncio

    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.exceptions import AppError
    from app.models.skill_intake import GitHubRequestWindow
    from app.skills.intake import github_budget

    owner, app = pg_engines
    other = create_async_engine(
        app.url.update_query_dict({"prepared_statement_cache_size": "10"}),
        pool_size=2,
        max_overflow=0,
    )
    monkeypatch.setattr(github_budget, "LIMIT", 3)
    try:
        attempts = await asyncio.gather(
            *(github_budget.account(store=store) for store in [app, other] * 4),
            return_exceptions=True,
        )
        assert attempts.count(None) == 3
        assert sum(isinstance(e, AppError) and e.status == 429 for e in attempts) == 5
        assert len(github_stores) == 2
        await github_stores[other.url].dispose()
        with pytest.raises(AppError) as limit:
            await github_budget.account(store=other)
        assert limit.value.details and int(str(limit.value.details["retry_after"])) > 3500
        async with owner.begin() as conn:
            await conn.execute(update(GitHubRequestWindow).values(hits=[1, 2, 3]))
        await github_budget.account(store=other)
        await github_budget.account(store=other, pause=120)
        await github_budget.account(store=app, pause=5)
        with pytest.raises(AppError) as wait:
            await github_budget.account(store=app)
        assert wait.value.details and 110 < int(str(wait.value.details["retry_after"])) <= 120
    finally:
        await other.dispose()


async def test_github_budget_during_single_checkout_request(pg_engines, github_stores, monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.models.skill_intake import GitHubRequestWindow
    from app.skills.intake import github_budget

    owner, app = pg_engines
    pool = create_async_engine(app.url, pool_size=1, max_overflow=0, pool_timeout=0.3)
    monkeypatch.setattr(github_budget, "engine", pool)
    try:
        async with pool.connect() as request:
            await github_budget.account()
            assert await request.scalar(select(GitHubRequestWindow.hits)) is None
        async with owner.connect() as audit:
            hits = await audit.scalar(select(GitHubRequestWindow.hits))
            assert hits and len(hits) == 1
        assert len(github_stores) == 1
    finally:
        await pool.dispose()
