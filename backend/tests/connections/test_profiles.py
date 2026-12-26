"""A user can finish a form, reconnect an account, and choose their own default."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connections import registry, service
from app.connections.contracts import HeaderAccount
from app.credentials.oauth_service import hash_oauth_state
from app.exceptions import ConflictError
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState
from app.models.organization import Organization, Tenant, TenantMember
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, AuthzSwitch, authz, seed_scope
from tests.authz.e07_support import foreign_tenant
from tests.authz.test_f04_credential_bindings import _per_user_tool
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.connections.fakes import DelegatedProvider
from tests.connections.test_provider_execution import enable_demo
from tests.connections.versions import connection_headers

__all__ = ["authz"]

ROOT = "/api/connections"
START = f"{ROOT}/start"
CALLBACK = f"{ROOT}/oauth/callback"
LOCAL = {"definition_key": "http_bearer", "label": "Work"}
REMOTE = {"definition_key": "calendar", "label": "Work", "provider_key": "demo"}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed_scope(db)


@pytest.fixture
def demo() -> Iterator[DelegatedProvider]:
    provider = DelegatedProvider()
    registry.register(provider)
    try:
        yield provider
    finally:
        registry.unregister(provider.key)


async def _create_local(client: AsyncClient, label: str, value: str) -> str:
    start = await client.post(
        START, json={**LOCAL, "label": label}, headers=await connection_headers(client)
    )
    assert start.status_code == 200, start.text
    profile = start.json()
    assert profile["kind"] == "form"
    assert profile["fields"][0]["name"] == "token"
    identifier = profile["connection_id"]
    saved = await client.post(
        f"{ROOT}/{identifier}/complete",
        json={"data": {"token": value}},
        headers=await connection_headers(client),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"kind": "active", "connection_id": identifier}
    assert value not in saved.text
    return identifier


async def _authorize(client: AsyncClient, label: str) -> str:
    start = await client.post(
        START,
        json={**REMOTE, "label": label, "scopes": ["calendar.read"]},
        headers=await connection_headers(client),
    )
    assert start.status_code == 200, start.text
    profile = start.json()
    assert profile["kind"] == "redirect"
    assert profile["state"] in profile["authorization_url"]
    complete = await client.get(CALLBACK, params={"code": "ok-" + label, "state": profile["state"]})
    assert complete.status_code == 200, complete.text
    assert "moldy.oauth.completed" in complete.text and profile["connection_id"] in complete.text
    replay = await client.get(CALLBACK, params={"code": "ok-" + label, "state": profile["state"]})
    assert replay.status_code == 400
    return profile["connection_id"]


async def test_builtin_connection_needs_no_company_setting_and_never_returns_the_credential(
    client: AsyncClient, db: AsyncSession
) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    assert "connection_providers" not in tenant.settings
    first = await _create_local(client, "Desk", "fixture-desk")
    second = await _create_local(client, "Mobile", "fixture-mobile")
    assert first != second
    listed = await client.get(ROOT, params={"definition_key": "http_bearer"})
    assert {row["id"] for row in listed.json()} == {first, second}
    assert "fixture-desk" not in listed.text and "credential_id" not in listed.text
    assert (await client.get(ROOT, params={"definition_key": "other"})).json() == []
    for key, expected in [(first, "fixture-desk"), (second, "fixture-mobile")]:
        current = await service.resolve_account(db, unit_context(TEST_USER_ID), UUID(key))
        assert isinstance(current, HeaderAccount)
        assert current.headers == {"Authorization": f"Bearer {expected}"}
    changed = await client.patch(
        f"{ROOT}/{first}", json={"label": "Home"}, headers=await connection_headers(client)
    )
    assert changed.json()["label"] == "Home"
    assert (
        await client.patch(
            f"{ROOT}/{first}", json={"label": "Mobile"}, headers=await connection_headers(client)
        )
    ).status_code == 409
    assert (
        await client.patch(
            f"{ROOT}/{first}", json={"is_default": True}, headers=await connection_headers(client)
        )
    ).status_code == 422
    assert (
        await client.post(
            f"{ROOT}/{first}/complete",
            json={"data": {"token": "later"}},
            headers=await connection_headers(client),
        )
    ).status_code == 409
    reconnect = await client.post(
        f"{ROOT}/{first}/reconnect", json={}, headers=await connection_headers(client)
    )
    assert reconnect.json()["kind"] == "form"
    assert "fixture-desk" not in reconnect.text
    renewed = await client.post(
        f"{ROOT}/{first}/complete",
        json={"data": {"token": "renewed"}},
        headers=await connection_headers(client),
    )
    assert renewed.status_code == 200
    account = await service.resolve_account(db, unit_context(TEST_USER_ID), UUID(first))
    assert (
        isinstance(account, HeaderAccount) and account.headers["Authorization"] == "Bearer renewed"
    )
    removed = await client.delete(f"{ROOT}/{first}", headers=await connection_headers(client))
    assert removed.json() == {"revoked_upstream": "unsupported"}
    assert (await client.get(f"{ROOT}/{first}")).status_code == 404
    assert (await client.get(f"{ROOT}/{second}")).status_code == 200
    assert await db.scalar(select(Credential.id).where(Credential.name == "Desk"))


async def test_start_requires_the_specific_type_configured_for_the_tool(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    rejected = await client.post(
        START,
        json={
            "definition_key": "http_basic",
            "label": "Mismatch",
            "resource": {"type": "tool", "id": str(tool.id)},
        },
        headers=await connection_headers(client),
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "connection_target_mismatch"
    assert (await client.get(ROOT)).json() == []


async def test_bound_connection_must_be_detached_before_removal(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db)
    started = await client.post(
        START,
        json={**LOCAL, "resource": {"type": "tool", "id": str(tool.id)}},
        headers=await connection_headers(client),
    )
    assert started.status_code == 200, started.text
    path = f"{ROOT}/{started.json()['connection_id']}"
    result = await client.post(
        f"{path}/complete",
        json={"data": {"token": "fixture-bound"}},
        headers=await connection_headers(client),
    )
    assert result.status_code == 200, result.text
    current = (await client.get(path)).json()
    [use] = current["used_by"]
    assert (
        use["resource_id"] == str(tool.id)
        and use["resource_name"] == tool.name
        and use["is_default"]
    )
    blocked = await client.delete(path, headers=await connection_headers(client))
    assert blocked.status_code == 409
    assert blocked.json()["error"]["details"]["resources"] == current["used_by"]
    assert (await client.delete(f"/api/credential-bindings/tool/{tool.id}")).status_code == 204
    assert (await client.delete(path, headers=await connection_headers(client))).status_code == 200


@pytest.mark.parametrize("foreign", ["user", "organization", "tenant"])
async def test_only_the_current_owner_can_manage_a_profile(
    client: AsyncClient, db: AsyncSession, foreign: str
) -> None:
    company = TEST_TENANT_ID
    organization = OTHER_ORG_ID if foreign == "organization" else TEST_ORG_ID
    if foreign == "tenant":
        company = await foreign_tenant(db)
        organization = uuid4()
        db.add(Organization(id=organization, tenant_id=company, name="Foreign", slug="another"))
        await db.flush()
    other = ConnectionProfile(
        id=uuid4(),
        tenant_id=company,
        provider_key="moldy",
        definition_key="openai",
        org_id=organization,
        user_id=OTHER_USER_ID if foreign == "user" else TEST_USER_ID,
        label="Other",
        status="pending",
    )
    db.add(other)
    await db.commit()
    assert (await client.get(ROOT)).json() == []
    path = f"{ROOT}/{other.id}"
    assert (await client.get(path)).status_code == 404
    assert (await client.patch(path, json={"label": "Other 2"})).status_code == 404
    assert (await client.post(path + "/reconnect", json={})).status_code == 404
    assert (await client.post(path + "/complete", json={"data": {}})).status_code == 404
    assert (await client.delete(path)).status_code == 404


async def test_external_accounts_require_company_opt_in_and_explicit_default_switch(
    client: AsyncClient, db: AsyncSession, demo: DelegatedProvider
) -> None:
    assert (await client.get(f"{ROOT}/catalog")).json() == {"enabled": True, "items": []}
    assert (
        await client.post(START, json=REMOTE, headers=await connection_headers(client))
    ).status_code == 403
    assert not demo.owners
    await enable_demo(db)
    [item] = (await client.get(f"{ROOT}/catalog")).json()["items"]
    assert item["provider_key"] == "demo" and item["definition_key"] == "calendar"
    first = await _authorize(client, "Work")
    second = await _authorize(client, "Personal")
    assert demo.scopes == ("calendar.read",)
    assert {owner.subject for owner in demo.owners} == {demo.owners[0].subject}
    assert all("@" not in owner.subject for owner in demo.owners)
    listed = await client.get(ROOT)
    assert "external-reference" not in listed.text
    assert {row["id"] for row in listed.json() if row["is_default"]} == {first}
    transfer = await client.patch(
        f"{ROOT}/{second}", json={"is_default": True}, headers=await connection_headers(client)
    )
    assert (
        transfer.json()["is_default"]
        and not (await client.get(f"{ROOT}/{first}")).json()["is_default"]
    )
    await client.patch(
        f"{ROOT}/{second}", json={"is_default": False}, headers=await connection_headers(client)
    )
    await _authorize(client, "Shared")
    assert not any(row["is_default"] for row in (await client.get(ROOT)).json())
    revoked = await client.delete(f"{ROOT}/{second}", headers=await connection_headers(client))
    assert revoked.json() == {"revoked_upstream": True}
    assert demo.revoked


@pytest.mark.parametrize(
    "reason", ["expired", "superseded", "disabled", "member_left", "cancelled"]
)
async def test_callback_checks_current_authority_and_consumes_the_matching_state_only(
    client: AsyncClient, db: AsyncSession, demo: DelegatedProvider, reason: str
) -> None:
    await enable_demo(db)
    started = (
        await client.post(START, json=REMOTE, headers=await connection_headers(client))
    ).json()
    state = started["state"]
    params = {"state": state, "code": "ok"}
    if reason == "expired":
        pending = await db.scalar(
            select(CredentialOAuthState).where(
                CredentialOAuthState.state_hash == hash_oauth_state(state)
            )
        )
        assert pending is not None
        pending.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    elif reason == "superseded":
        newer = await client.post(
            f"{ROOT}/{started['connection_id']}/reconnect",
            json={},
            headers=await connection_headers(client),
        )
        assert newer.json()["state"] != state
    elif reason == "disabled":
        tenant = await db.get_one(Tenant, TEST_TENANT_ID)
        tenant.settings = {**tenant.settings, "connection_providers": {"demo": False}}
    elif reason == "member_left":
        member = await db.get_one(TenantMember, (TEST_TENANT_ID, TEST_USER_ID))
        member.status = "removed"
    else:
        params = {"state": state, "error": "declined"}
    await db.commit()
    wrong = await client.get("/api/oauth2-credential/callback", params=params)
    assert wrong.status_code == 400
    result = await client.get(CALLBACK, params=params)
    assert "moldy.oauth.completed" not in result.text
    assert result.status_code == 400 if reason == "expired" else "moldy.oauth.failed" in result.text
    assert (await client.get(CALLBACK, params={"state": state, "code": "ok"})).status_code == 400
    row = await db.get_one(ConnectionProfile, UUID(started["connection_id"]))
    assert row.status == "pending" and row.external_account_ref is None


async def test_company_opt_out_only_disables_external_connections(
    client: AsyncClient, db: AsyncSession, demo: DelegatedProvider
) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "connection_providers": {"moldy": False, "demo": False}}
    await db.commit()
    assert (await client.get(f"{ROOT}/catalog")).json() == {"enabled": True, "items": []}
    denied = await client.post(START, json=REMOTE, headers=await connection_headers(client))
    assert denied.status_code == 403 and not demo.owners
    assert await db.scalar(select(ConnectionProfile.id)) is None
    local = await _create_local(client, "회의", "local-only")
    saved = await db.get_one(ConnectionProfile, UUID(local))
    assert saved.provider_key == "moldy" and saved.status == "active"


@pytest.mark.parametrize(
    "data",
    [{}, {"token": ""}, {"token": ["wrong type"]}, {"token": "fixture", "other": "undeclared"}],
)
async def test_invalid_credentials_do_not_finish_or_consume_the_form(
    client: AsyncClient, data: dict
) -> None:
    start = await client.post(START, json=LOCAL, headers=await connection_headers(client))
    path = f"{ROOT}/{start.json()['connection_id']}"
    invalid = await client.post(
        path + "/complete", json={"data": data}, headers=await connection_headers(client)
    )
    assert invalid.status_code == 422
    assert (await client.get(path)).json()["status"] == "pending"
    assert (
        await client.post(
            path + "/complete",
            json={"data": {"token": "valid"}},
            headers=await connection_headers(client),
        )
    ).status_code == 200


async def test_reconnecting_a_personal_key_needs_edit_permission(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch
) -> None:
    identifier = await _create_local(client, "Workspace", "original")
    path = f"{ROOT}/{identifier}"
    assert (
        await client.post(path + "/reconnect", json={}, headers=await connection_headers(client))
    ).status_code == 200
    authz.use()
    denied = await client.post(
        path + "/complete",
        json={"data": {"token": "replacement"}},
        headers=await connection_headers(client),
    )
    assert denied.status_code in (403, 404)
    original = await service.resolve_account(db, unit_context(TEST_USER_ID), UUID(identifier))
    assert isinstance(original, HeaderAccount)
    assert original.headers == {"Authorization": "Bearer original"}


async def test_direct_credential_status_change_also_updates_the_profile(
    client: AsyncClient, db: AsyncSession
) -> None:
    identifier = UUID(await _create_local(client, "Calendar", "same"))
    row = await db.get_one(ConnectionProfile, identifier)
    key_path = f"/api/credentials/{row.credential_id}"
    shown = await client.get(key_path)
    assert shown.status_code == 200, shown.text
    disabled = await client.patch(
        key_path, json={"status": "disabled"}, headers={"If-Match": shown.headers["ETag"]}
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.headers["ETag"] != shown.headers["ETag"]
    await db.refresh(row)
    assert row.status == "revoked"
    with pytest.raises(ConflictError):
        await service.resolve_account(db, unit_context(TEST_USER_ID), identifier)
    stale = await client.patch(
        key_path, json={"status": "active"}, headers={"If-Match": shown.headers["ETag"]}
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    await db.refresh(row)
    assert row.status == "revoked"
    active = await client.patch(
        key_path, json={"status": "active"}, headers={"If-Match": disabled.headers["ETag"]}
    )
    assert active.status_code == 200, active.text
    await db.refresh(row)
    assert row.status == "active"
    tool = await _per_user_tool(db)
    connected = await client.put(
        f"/api/credential-bindings/tool/{tool.id}",
        json={"profile_id": str(identifier)},
        headers=await connection_headers(client),
    )
    assert connected.status_code == 200, connected.text
    account = await service.resolve_account(db, unit_context(TEST_USER_ID), identifier)
    assert isinstance(account, HeaderAccount)
    assert account.headers == {"Authorization": "Bearer same"}


async def test_external_credential_revision_changes_only_after_another_authorization(
    client: AsyncClient, db: AsyncSession, demo: DelegatedProvider
) -> None:
    await enable_demo(db)
    account = await _authorize(client, "One")
    row = await db.get_one(ConnectionProfile, UUID(account))
    assert row.credential_revision == 1
    second = await _authorize(client, "Two")
    assert (
        await client.patch(
            f"{ROOT}/{second}", json={"is_default": True}, headers=await connection_headers(client)
        )
    ).status_code == 200
    assert (
        await client.patch(
            f"{ROOT}/{account}", json={"label": "First"}, headers=await connection_headers(client)
        )
    ).status_code == 200
    await db.refresh(row)
    assert row.credential_revision == 1 and not row.is_default and row.label == "First"
    path = f"{ROOT}/{account}/reconnect"
    cancelled = (await client.post(path, json={}, headers=await connection_headers(client))).json()
    await client.get(CALLBACK, params={"state": cancelled["state"], "error": "denied"})
    await db.refresh(row)
    assert row.credential_revision == 1
    reconnect = (await client.post(path, json={}, headers=await connection_headers(client))).json()
    ok = await client.get(CALLBACK, params={"state": reconnect["state"], "code": "ok-One"})
    assert "moldy.oauth.completed" in ok.text
    await db.refresh(row)
    assert row.credential_revision == 2 and not row.is_default
    assert (
        await client.delete(f"{ROOT}/{account}", headers=await connection_headers(client))
    ).status_code == 200
    newer = await _authorize(client, "First")
    assert newer != account


async def test_a_provider_outage_during_removal_keeps_the_other_account_and_records_the_result(
    client: AsyncClient, db: AsyncSession, demo: DelegatedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz import audit_actions
    from app.connections.contracts import Profile
    from app.models.audit_event import AuditEvent

    await enable_demo(db)
    retained = await _authorize(client, "Work")
    target = await _authorize(client, "Personal")

    attempted: set[str | None] = set()

    async def unavailable(profile: Profile) -> bool:
        attempted.add(profile.external_account_ref)
        raise TimeoutError("service unavailable")

    monkeypatch.setattr(demo, "revoke", unavailable)
    removed = await client.delete(f"{ROOT}/{target}", headers=await connection_headers(client))
    assert attempted == {"external-reference-Personal"}
    assert removed.status_code == 200 and removed.json() == {"revoked_upstream": False}
    assert (await client.get(f"{ROOT}/{target}")).status_code == 404
    [account] = (await client.get(ROOT, params={"definition_key": "calendar"})).json()
    assert account["id"] == retained and account["is_default"] and account["status"] == "active"
    entry = await db.scalar(
        select(AuditEvent).where(
            AuditEvent.target_id == target,
            AuditEvent.action == audit_actions.CONNECTION_REVOKE,
        )
    )
    assert entry and entry.actor_user_id == TEST_USER_ID
    assert entry.event_metadata == {"provider_key": "demo", "revoked_upstream": False}


async def test_retired_profiles_switch_keeps_local_access_and_current_company_choices(
    db: AsyncSession, client: AsyncClient, demo: DelegatedProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import Settings

    monkeypatch.setenv("CONNECTION_PROFILES_ENABLED", "false")
    assert not hasattr(Settings(), "connection_profiles_enabled")
    local = await _create_local(client, "업무", "local-fixture")
    await enable_demo(db)
    assert any(
        item["provider_key"] == demo.key
        for item in (await client.get(f"{ROOT}/catalog")).json()["items"]
    )

    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "connection_providers": {demo.key: False}}
    await db.commit()
    assert (await client.get(f"{ROOT}/{local}")).json()["status"] == "active"
    denied = await client.post(START, json=REMOTE, headers=await connection_headers(client))
    assert denied.status_code == 403 and not demo.owners

    await enable_demo(db)
    remote = await _authorize(client, "업무 일정")
    assert (await client.get(f"{ROOT}/{remote}")).json()["status"] == "active"
