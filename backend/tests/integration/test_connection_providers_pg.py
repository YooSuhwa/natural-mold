"""Concurrent account selection and one-time OAuth completion with PostgreSQL RLS."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from fastapi import FastAPI, Request
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz import audit_actions
from app.config import settings
from app.connections import registry
from app.database import SessionTenant, tenant_session
from app.dependencies import get_db
from app.models.audit_event import AuditEvent
from app.models.connection_profile import ConnectionProfile
from tests.authz.d04_support import seed_scope
from tests.authz.e01_support import add_credential
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.connections.fakes import DelegatedProvider
from tests.connections.test_provider_execution import enable_demo
from tests.connections.versions import connection_headers

pytestmark = pytest.mark.integration
ROOT = "/api/connections"
CALLBACK = ROOT + "/oauth/callback"
CTX = unit_context(TEST_USER_ID)


@pytest.fixture
async def accounts(
    test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], UUID]]:
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        provider = DelegatedProvider()
        registry.register(provider)
        try:
            async with AsyncSession(admin, expire_on_commit=False) as owner:
                await seed_scope(owner)
                await enable_demo(owner)
            maker = async_sessionmaker(app, expire_on_commit=False)
            monkeypatch.setattr(settings, "db_rls_enabled", True)

            async def request_db(request: Request) -> AsyncIterator[AsyncSession]:
                if request.url.path == CALLBACK:
                    async with maker() as pending:
                        yield pending
                else:
                    async with tenant_session(CTX, maker=maker) as db:
                        yield db

            monkeypatch.setitem(test_app.dependency_overrides, get_db, request_db)
            yield maker, lab.tenant_b
        finally:
            registry.unregister(provider.key)
            await app.dispose()
            await admin.dispose()


async def _start(client: AsyncClient, label: str) -> tuple[str, str]:
    response = await client.post(
        ROOT + "/start",
        json={"provider_key": "demo", "definition_key": "calendar", "label": label},
        headers=await connection_headers(client),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return body["connection_id"], body["state"]


async def test_only_one_callback_can_finish_the_same_account(
    accounts: tuple[async_sessionmaker[AsyncSession], UUID], client: AsyncClient
) -> None:
    maker, other = accounts
    key, state = await _start(client, "First")
    async with asyncio.timeout(30):
        responses = await asyncio.gather(
            *(client.get(CALLBACK, params={"state": state, "code": "ok"}) for _ in range(2))
        )
    assert sorted(r.status_code for r in responses) == [200, 400]
    restored = (await client.get(f"{ROOT}/{key}")).json()
    assert restored["status"] == "active" and restored["is_default"]
    async with tenant_session(CTX, maker=maker) as db:
        event = (
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.action == audit_actions.CONNECTION_COMPLETE,
                    AuditEvent.target_id == key,
                )
            )
        ).one()
        assert event.actor_user_id == CTX.user_id and event.tenant_id == CTX.tenant_id
    async with tenant_session(SessionTenant(other, CTX.user_id), maker=maker) as foreign:
        assert await foreign.get(ConnectionProfile, UUID(key)) is None


async def test_two_tabs_leave_exactly_one_default_after_switching(
    accounts: tuple[async_sessionmaker[AsyncSession], UUID], client: AsyncClient
) -> None:
    first, second = await _start(client, "Desk"), await _start(client, "Home")
    async with asyncio.timeout(30):
        results = await asyncio.gather(
            *(
                client.get(CALLBACK, params={"state": state, "code": f"ok-{key}"})
                for key, state in (first, second)
            )
        )
    assert all("moldy.oauth.completed" in result.text for result in results)
    snapshot = await client.get(ROOT)
    visible = snapshot.json()
    assert len([row for row in visible if row["is_default"]]) == 1
    async with asyncio.timeout(30):
        changes = await asyncio.gather(
            *(
                client.patch(
                    f"{ROOT}/{key}",
                    json={"is_default": True},
                    headers={"If-Match": snapshot.headers["etag"]},
                )
                for key, _ in (first, second)
            )
        )
    assert sorted(result.status_code for result in changes) == [200, 409], [r.text for r in changes]
    stale = next(index for index, response in enumerate(changes) if response.status_code == 409)
    assert changes[stale].json()["error"]["code"] == "stale_version"
    retry_id = (first, second)[stale][0]
    reselected = await client.patch(
        f"{ROOT}/{retry_id}", json={"is_default": True}, headers=await connection_headers(client)
    )
    assert reselected.status_code == 200, reselected.text
    profiles = (await client.get(ROOT)).json()
    assert {row["id"] for row in profiles} == {first[0], second[0]}
    [selected] = [row for row in profiles if row["is_default"]]
    assert selected["id"] == retry_id


async def test_editing_a_credential_and_renaming_its_profile_preserves_both_changes(
    accounts: tuple[async_sessionmaker[AsyncSession], UUID], client: AsyncClient
) -> None:
    maker, _ = accounts
    async with tenant_session(CTX, maker=maker) as db:
        key = await add_credential(db)
        account = ConnectionProfile(
            tenant_id=CTX.tenant_id,
            org_id=CTX.org_id,
            user_id=CTX.user_id,
            credential_id=key.id,
            label="Personal",
            definition_key=key.definition_key,
        )
        db.add(account)
        await db.commit()
        profile_id = account.id
        key_path = f"/api/credentials/{key.id}"
    headers = await connection_headers(client)
    shown = await client.get(key_path)
    assert shown.status_code == 200, shown.text
    async with asyncio.timeout(30):
        rename, disable = await asyncio.gather(
            client.patch(f"{ROOT}/{profile_id}", json={"label": "Desk"}, headers=headers),
            client.patch(
                key_path, json={"status": "disabled"}, headers={"If-Match": shown.headers["ETag"]}
            ),
        )
    assert disable.status_code == 200, disable.text
    assert disable.headers["ETag"] != shown.headers["ETag"]
    if rename.status_code == 409:
        assert rename.json()["error"]["code"] == "stale_version"
        rename = await client.patch(
            f"{ROOT}/{profile_id}", json={"label": "Desk"}, headers=await connection_headers(client)
        )
    assert rename.status_code == 200, rename.text
    async with tenant_session(CTX, maker=maker) as db:
        updated = await db.get_one(ConnectionProfile, profile_id)
        assert updated.label == "Desk" and updated.status == "revoked"
    stale = await client.patch(
        key_path, json={"status": "active"}, headers={"If-Match": shown.headers["ETag"]}
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    active = await client.patch(
        key_path, json={"status": "active"}, headers={"If-Match": disable.headers["ETag"]}
    )
    assert active.status_code == 200, active.text
    async with tenant_session(CTX, maker=maker) as db:
        restored = await db.get_one(ConnectionProfile, profile_id)
        assert restored.status == "active" and restored.label == "Desk"
