"""With row-level security on, the check before each send still reads the key it is about to use."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import ShieldedAsyncSession, tenant_session
from app.exceptions import AppError
from app.llm_gateway import registry
from app.llm_gateway.contracts import CallSpec, Route
from app.models.credential import Credential
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.tenant_members_native_fixture import NativeSessions, seed_admin_race


async def test_an_expired_key_is_refused_before_each_send_with_postgres_rls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    today = datetime.now(UTC).date()
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url), pool_size=1, max_overflow=0)
        seed = async_sessionmaker(admin, expire_on_commit=False)
        session = async_sessionmaker(app, class_=ShieldedAsyncSession)
        monkeypatch.setattr(
            registry, "tenant_session", lambda spec: tenant_session(spec, maker=session)
        )
        try:
            company = await seed_admin_race(NativeSessions(seed, seed, seed))
            person, org_id = company.actors[0].id, company.organization_ids[0]
            owners = {
                "personal": {"tenant_id": company.tenant_id, "org_id": org_id, "user_id": person},
                "tenant": {"tenant_id": company.tenant_id, "is_system": True},
                "platform": {"is_system": True},
            }
            spec = CallSpec("chat", company.tenant_id, org_id=org_id, user_id=person)
            for scope, owner in owners.items():
                async with seed.begin() as db:
                    key = Credential(
                        scope=scope,
                        definition_key="openai",
                        name=scope,
                        data_encrypted="fixture",
                        key_id="fixture",
                        expires_on=today + timedelta(days=1),
                        **owner,
                    )
                    db.add(key)
                route = Route("openai", "gpt-example", "", credential_id=key.id)
                await registry.require_current_key(spec, route)
                async with seed.begin() as db:
                    (await db.get_one(Credential, key.id)).expires_on = today - timedelta(days=2)
                with pytest.raises(AppError) as refused:
                    await registry.require_current_key(spec, route)
                assert refused.value.code == "credential_expired", scope
        finally:
            await app.dispose()
            await admin.dispose()
