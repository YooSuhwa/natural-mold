"""Account isolation, the company switch, callback-independent tool calls and receipts."""

import asyncio
from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.connections import registry, service
from app.connections.contracts import UnknownExecution
from app.exceptions import ConflictError, ExternalServiceError, ForbiddenError, NotFoundError
from app.models.audit_event import AuditEvent
from app.models.connection_profile import ConnectionProfile
from app.models.organization import Tenant
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.tenant_invitation_fixture import grant_tenant_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.connections.fakes import DelegatedProvider

ADMIN = f"/api/tenants/{TEST_TENANT_ID}/connection-providers"
CTX = unit_context(TEST_USER_ID)


@pytest.fixture
def provider() -> Iterator[DelegatedProvider]:
    adapter = DelegatedProvider()
    registry.register(adapter)
    try:
        yield adapter
    finally:
        registry.unregister(adapter.key)


@pytest.fixture
async def profile(db: AsyncSession, provider: DelegatedProvider) -> ConnectionProfile:
    await seed_scope(db)
    profile = ConnectionProfile(
        id=uuid4(),
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        user_id=TEST_USER_ID,
        provider_key=provider.key,
        definition_key="calendar",
        label="Work",
        external_account_ref="account",
    )
    db.add(profile)
    await db.commit()
    return profile


async def enable_demo(db: AsyncSession) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "connection_providers": {"demo": True}}
    await db.commit()


async def test_provider_toggles_use_the_company_revision_and_record_each_change(
    client: AsyncClient, db: AsyncSession, profile: ConnectionProfile, provider: DelegatedProvider
) -> None:
    assert (await client.get(ADMIN)).status_code == 403
    assert (await client.put(f"{ADMIN}/demo", json={"enabled": True})).status_code == 403
    await grant_tenant_admin(db, TEST_TENANT_ID, TEST_USER_ID)
    first = await client.get(ADMIN)
    assert first.status_code == 200, first.text
    [item] = first.json()["items"]
    assert item["enabled"] is False
    assert item["token_storage"] == provider.token_storage and item["docs_url"] == provider.docs_url
    assert (await client.put(f"{ADMIN}/moldy", json={"enabled": False})).status_code == 422
    assert (await client.put(f"{ADMIN}/demo", json={"enabled": True})).status_code == 409
    assert await service.provider_enabled(db, TEST_TENANT_ID, "moldy")
    with pytest.raises(ForbiddenError):
        await service.invoke_provider(
            db, CTX, profile.id, provider.tools[0], {}, idempotency_key="first"
        )

    update = {"If-Match": first.headers["etag"]}
    enabled = await client.put(f"{ADMIN}/demo", json={"enabled": True}, headers=update)
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True
    assert enabled.headers["etag"] != first.headers["etag"]
    stale = await client.put(f"{ADMIN}/demo", json={"enabled": False}, headers=update)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale_version")
    assert await service.list_provider_tools(db, CTX, profile.id) == provider.tools
    receipt = await service.invoke_provider(
        db, CTX, profile.id, provider.tools[0], {}, idempotency_key="second"
    )
    assert receipt.content == {"created": True}
    await db.commit()
    disabled = await client.put(
        f"{ADMIN}/demo", json={"enabled": False}, headers={"If-Match": enabled.headers["etag"]}
    )
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False
    with pytest.raises(ForbiddenError):
        await service.invoke_provider(
            db, CTX, profile.id, provider.tools[0], {}, idempotency_key="third"
        )
    assert provider.calls == ["second"]
    events = (
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == audit_actions.TENANT_CONNECTION_PROVIDER_UPDATE)
            .order_by(AuditEvent.created_at)
        )
    ).all()
    assert [(e.actor_user_id, e.event_metadata) for e in events] == [
        (
            TEST_USER_ID,
            {
                "tenant_id": str(TEST_TENANT_ID),
                "provider_key": "demo",
                "before": False,
                "after": True,
            },
        ),
        (
            TEST_USER_ID,
            {
                "tenant_id": str(TEST_TENANT_ID),
                "provider_key": "demo",
                "before": True,
                "after": False,
            },
        ),
    ]


async def test_provider_denies_other_users_and_inactive_accounts(
    db: AsyncSession, profile: ConnectionProfile, provider: DelegatedProvider
) -> None:
    await enable_demo(db)
    with pytest.raises(NotFoundError):
        await service.resolve_account(db, unit_context(OTHER_USER_ID), profile.id)
    profile.status = "auth_needed"
    await db.commit()
    with pytest.raises(ConflictError):
        await service.invoke_provider(
            db, CTX, profile.id, provider.tools[0], {}, idempotency_key="denied"
        )
    assert not provider.calls


@pytest.mark.parametrize("lookup", [True, False])
async def test_interrupted_write_uses_a_receipt_or_remains_unknown(
    db: AsyncSession,
    profile: ConnectionProfile,
    provider: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
    lookup: bool,
) -> None:
    await enable_demo(db)

    async def interrupted(*_args, idempotency_key, **_kwargs):
        provider.calls.append(idempotency_key)
        raise TimeoutError

    monkeypatch.setattr(provider, "invoke", interrupted)
    if not lookup:
        monkeypatch.setattr(
            provider,
            "capabilities",
            frozenset(c for c in provider.capabilities if c != "execution_lookup"),
        )
        monkeypatch.setattr(provider, "find_execution", AsyncMock(side_effect=AssertionError))
    send = service.invoke_provider(
        db,
        CTX,
        profile.id,
        provider.tools[0],
        {},
        idempotency_key="only",
        deadline=asyncio.get_running_loop().time() + 30,
    )
    if lookup:
        assert (await send).content == {"created": True}
    else:
        with pytest.raises(UnknownExecution):
            await send
    assert provider.calls == ["only"]


async def test_an_unregistered_adapter_stays_unavailable_until_it_returns(
    client: AsyncClient,
    db: AsyncSession,
    profile: ConnectionProfile,
    provider: DelegatedProvider,
) -> None:
    await grant_tenant_admin(db, TEST_TENANT_ID, TEST_USER_ID)
    await enable_demo(db)
    assert await service.list_provider_tools(db, CTX, profile.id) == provider.tools
    registry.unregister(provider.key)
    try:
        assert (await client.get(ADMIN)).json()["items"] == []
        assert await service.provider_enabled(db, TEST_TENANT_ID, "moldy")
        assert not await service.provider_enabled(db, TEST_TENANT_ID, profile.provider_key)
        with pytest.raises(NotFoundError):
            await service.list_provider_tools(db, CTX, profile.id)
    finally:
        registry.register(provider)
    assert await service.list_provider_tools(db, CTX, profile.id) == provider.tools


async def test_expired_execution_deadline_does_not_submit_an_external_write(
    db: AsyncSession,
    profile: ConnectionProfile,
    provider: DelegatedProvider,
) -> None:
    await enable_demo(db)
    with pytest.raises(ExternalServiceError) as denied:
        await service.invoke_provider(
            db,
            CTX,
            profile.id,
            provider.tools[0],
            {},
            idempotency_key="expired",
            deadline=asyncio.get_running_loop().time(),
        )
    assert denied.value.code == "connection_provider_deadline"
    assert not provider.calls


async def test_ambiguous_provider_catalog_cannot_be_pinned(
    db: AsyncSession,
    profile: ConnectionProfile,
    provider: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await enable_demo(db)
    monkeypatch.setattr(provider, "tools", (*provider.tools, provider.tools[0]))
    with pytest.raises(ValueError, match="중복"):
        await service.list_provider_tools(db, CTX, profile.id)
    assert not provider.calls


async def test_tool_access_keeps_the_credential_revision_chosen_before_approval(
    db: AsyncSession, profile: ConnectionProfile, provider: DelegatedProvider
) -> None:
    await enable_demo(db)
    pinned = profile.credential_revision
    profile.credential_revision += 1
    await db.commit()
    with pytest.raises(ConflictError) as changed:
        await service.invoke_provider(
            db,
            CTX,
            profile.id,
            provider.tools[0],
            {},
            idempotency_key="pinned",
            expected_revision=pinned,
        )
    assert changed.value.code == "connection_changed" and not provider.calls
    with pytest.raises(ConflictError):
        await service.resolve_account(db, CTX, profile.id, expected_revision=pinned)
    with pytest.raises(ConflictError):
        await service.list_provider_tools(db, CTX, profile.id, expected_revision=pinned)
    with pytest.raises(ConflictError):
        await service.find_execution(db, CTX, profile.id, "pinned", expected_revision=pinned)
    accepted = await service.invoke_provider(
        db,
        CTX,
        profile.id,
        provider.tools[0],
        {},
        idempotency_key="chosen",
        expected_revision=profile.credential_revision,
    )
    assert accepted.content == {"created": True}


@pytest.mark.parametrize("change", ["company_off", "new_grant"])
async def test_an_account_change_during_the_status_check_stops_the_write(
    db: AsyncSession,
    profile: ConnectionProfile,
    provider: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    await enable_demo(db)
    revision = profile.credential_revision

    async def check_status(_profile):
        if change == "company_off":
            tenant = await db.get_one(Tenant, TEST_TENANT_ID)
            tenant.settings = {**tenant.settings, "connection_providers": {"demo": False}}
        else:
            profile.credential_revision += 1
        await db.commit()
        return "active"

    monkeypatch.setattr(provider, "status", check_status)
    expected = ForbiddenError if change == "company_off" else ConflictError
    with pytest.raises(expected):
        await service.invoke_provider(
            db,
            CTX,
            profile.id,
            provider.tools[0],
            {},
            idempotency_key="queued",
            expected_revision=revision,
        )
    assert not provider.calls


async def test_only_an_explicit_company_choice_changes_the_provider(
    client: AsyncClient, db: AsyncSession, profile: ConnectionProfile, provider: DelegatedProvider
) -> None:
    await grant_tenant_admin(db, TEST_TENANT_ID, TEST_USER_ID)
    current = await client.get(ADMIN)
    headers = {"If-Match": current.headers["etag"]}
    expected = {
        "provider_key": provider.key,
        "name": provider.name,
        "kind": provider.kind,
        "token_storage": provider.token_storage,
        "docs_url": provider.docs_url,
        "enabled": False,
    }
    item = next(row for row in current.json()["items"] if row["provider_key"] == provider.key)
    assert item == expected
    route = f"{ADMIN}/{provider.key}"
    for value in ("true", 1, None):
        invalid = await client.put(route, json={"enabled": value}, headers=headers)
        assert invalid.status_code == 422
    unchanged = await client.put(route, json={"enabled": False}, headers=headers)
    assert unchanged.json() == expected and unchanged.headers["etag"] == current.headers["etag"]
    assert not await service.provider_enabled(db, profile.tenant_id, provider.key)
    assert (
        await db.scalar(
            select(AuditEvent.id).where(
                AuditEvent.action == audit_actions.TENANT_CONNECTION_PROVIDER_UPDATE
            )
        )
        is None
    )
    accepted = await client.put(route, json={"enabled": True}, headers=headers)
    assert accepted.json() == {**expected, "enabled": True}
    assert accepted.headers["etag"] != current.headers["etag"]
