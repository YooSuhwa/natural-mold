import csv
from io import StringIO

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import ShieldedAsyncSession, tenant_session
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.model import Model
from app.routers.tenant_audit import tenant_audit_context
from app.services.agent_register import register_csv
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.tenant_members_native_fixture import NativeSessions, seed_admin_race


async def test_register_stream_keeps_the_company_scope_with_postgres_rls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url), pool_size=1, max_overflow=0)
        seed = async_sessionmaker(admin, expire_on_commit=False)
        session = async_sessionmaker(app, class_=ShieldedAsyncSession)
        try:
            sessions = NativeSessions(seed, seed, seed)
            companies = (await seed_admin_race(sessions), await seed_admin_race(sessions))
            async with seed.begin() as db:
                for company in companies:
                    model = Model(
                        tenant_id=company.tenant_id,
                        provider="test",
                        model_name="example-v1",
                        display_name="Example",
                    )
                    db.add(model)
                    await db.flush()
                    for org_id in company.organization_ids:
                        db.add(
                            Agent(
                                user_id=company.actors[0].id,
                                org_id=org_id,
                                tenant_id=company.tenant_id,
                                model_id=model.id,
                                name="Example",
                                system_prompt="Example",
                            )
                        )
            for company in companies:
                actor = company.actors[0]
                user = CurrentUser(
                    id=actor.id, email=actor.email, name="Example", is_super_user=False
                )
                async with tenant_session(None, maker=session) as db:
                    context = await tenant_audit_context(company.tenant_id, user, db)
                    report = b"".join([chunk async for chunk in register_csv(db, context)])
                rows = csv.DictReader(StringIO(report.decode("utf-8-sig")))
                assert {row["조직 ID"] for row in rows} == {
                    str(org) for org in company.organization_ids
                }
        finally:
            await app.dispose()
            await admin.dispose()
