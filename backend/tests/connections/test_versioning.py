from __future__ import annotations

from uuid import UUID

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.models.audit_event import AuditEvent
from app.models.connection_profile import ConnectionProfile
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.test_f04_credential_bindings import _per_user_tool
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, register_session

ROOT = "/api/connections"
BINDINGS = "/api/credential-bindings"
LOCAL = {"definition_key": "http_bearer", "label": "Desk"}
INPUT = {"data": {"token": "local-only-entry"}}


def _match(response: Response) -> dict[str, str]:
    assert response.status_code < 300, response.text
    version = response.headers["etag"]
    assert version.startswith('"') and version.endswith('"')
    return {"If-Match": version}


def _stale(response: Response) -> None:
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "stale_version"


@pytest.mark.parametrize("version", [None, "*", '"outdated"'])
async def test_start_requires_the_version_of_the_owners_list(
    version: str | None, client: AsyncClient, db: AsyncSession
) -> None:
    await seed_scope(db)
    headers = {} if version is None else {"If-Match": version}
    _stale(await client.post(ROOT + "/start", json=LOCAL, headers=headers))
    assert (await client.get(ROOT)).json() == []


async def test_authorization_chain_uses_new_versions_and_records_only_successes(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    before = _match(await client.get(ROOT))
    assert before == _match(await client.get(ROOT + "?definition_key=http_bearer"))
    assert before == _match(await client.get(BINDINGS))
    started = await client.post(ROOT + "/start", headers=before, json=LOCAL)
    pending = _match(started)
    assert before != pending
    key = started.json()["connection_id"]
    path = f"{ROOT}/{key}"
    assert pending == _match(await client.get(path))
    _stale(await client.post(path + "/complete", json=INPUT))
    _stale(await client.post(path + "/complete", json=INPUT, headers=before))
    active = _match(await client.post(path + "/complete", headers=pending, json=INPUT))
    assert active != pending and active == _match(await client.get(ROOT))
    _stale(await client.post(path + "/reconnect", json={}))
    newer = _match(await client.post(path + "/reconnect", json={}, headers=active))
    assert newer != active
    _stale(await client.post(path + "/complete", json=INPUT, headers=active))
    renewed = _match(await client.post(path + "/complete", json=INPUT, headers=newer))
    assert renewed != newer
    _stale(await client.patch(path, json={"label": "Outdated"}, headers=newer))
    _stale(await client.patch(path, json={"label": "Outdated"}))
    changed = _match(await client.patch(path, headers=renewed, json={"label": "Updated"}))
    assert changed != renewed
    _stale(await client.delete(path))
    _stale(await client.delete(path, headers=renewed))
    assert (await client.get(path)).json()["label"] == "Updated"
    removed = _match(await client.delete(path, headers=changed))
    assert removed != changed and removed == _match(await client.get(ROOT))
    assert (await client.get(path)).status_code == 404
    events = list(
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.target_type == "connection_profile",
                AuditEvent.target_id == key,
                AuditEvent.outcome == "success",
            )
        )
    )
    assert sorted(e.action for e in events) == sorted(
        [
            audit_actions.CONNECTION_START,
            audit_actions.CONNECTION_COMPLETE,
            audit_actions.CONNECTION_START,
            audit_actions.CONNECTION_COMPLETE,
            audit_actions.CONNECTION_UPDATE,
            audit_actions.CONNECTION_REVOKE,
        ]
    )
    assert all(
        e.actor_user_id == TEST_USER_ID
        and e.tenant_id == TEST_TENANT_ID
        and e.org_id == TEST_ORG_ID
        for e in events
    )
    assert all("local-only-entry" not in str(e.event_metadata) for e in events)


async def test_profile_selection_requires_current_etag_and_legacy_calls_still_work(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    tool = await _per_user_tool(db)
    start = await client.post(ROOT + "/start", headers=_match(await client.get(ROOT)), json=LOCAL)
    key = start.json()["connection_id"]
    path = f"{ROOT}/{key}"
    version = _match(await client.post(path + "/complete", headers=_match(start), json=INPUT))
    binding = f"{BINDINGS}/tool/{tool.id}"
    body = {"profile_id": key, "is_default": True}
    _stale(await client.put(binding, json=body))
    _stale(await client.put(binding, json=body, headers=_match(start)))
    added = await client.put(binding, json=body, headers=version)
    linked = _match(added)
    assert linked != version and linked == _match(await client.get(ROOT))
    _stale(await client.delete(path, headers=version))
    _stale(await client.delete(binding, params={"profile_id": key}))
    _stale(await client.delete(binding, params={"profile_id": key}, headers=version))
    assert (await client.get(path)).json()["used_by"][0]["is_default"]
    deleted = await client.delete(binding, params={"profile_id": key}, headers=linked)
    assert deleted.status_code == 204
    assert _match(deleted) != linked and _match(deleted) == _match(await client.get(BINDINGS))
    credential = {"credential_id": added.json()["credential_id"]}
    _stale(await client.put(binding, json=credential, headers=linked))
    for default in [True, False]:
        _stale(await client.put(binding, json={**credential, "is_default": default}))
    assert (await client.put(binding, json=credential)).status_code == 200
    assert (await client.delete(binding)).status_code == 204
    events = list(
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.actor_user_id == TEST_USER_ID,
                AuditEvent.action.in_(
                    [
                        audit_actions.CREDENTIAL_BINDING_CREATE,
                        audit_actions.CREDENTIAL_BINDING_DELETE,
                    ]
                ),
            )
        )
    )
    assert all(e.tenant_id == TEST_TENANT_ID and e.org_id == TEST_ORG_ID for e in events)
    actions = [e.action for e in events]
    assert actions.count(audit_actions.CREDENTIAL_BINDING_CREATE) == 2
    assert actions.count(audit_actions.CREDENTIAL_BINDING_DELETE) == 2


async def test_foreign_updates_do_not_invalidate_the_owners_view(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    version = _match(await client.get(ROOT))
    row = ConnectionProfile(
        user_id=OTHER_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        definition_key="http_bearer",
        provider_key="moldy",
        label="Other",
        status="pending",
    )
    db.add(row)
    await db.commit()
    assert _match(await client.get(ROOT)) == version
    assert (await client.patch(f"{ROOT}/{row.id}", json={"label": "Different"})).status_code == 404
    assert (await client.post(ROOT + "/start", headers=version, json=LOCAL)).status_code == 200


async def test_cookie_session_requires_csrf_for_all_account_changes(
    raw_client: AsyncClient,
) -> None:
    session = await register_session(
        raw_client, email="profile-owner@example.com", name="Profile owner"
    )
    session.apply(raw_client)
    headers = _match(await raw_client.get(ROOT))
    denied = await raw_client.post(ROOT + "/start", headers=headers, json=LOCAL)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "csrf_mismatch"
    started = await raw_client.post(
        ROOT + "/start", headers={**headers, **session.headers()}, json=LOCAL
    )
    assert started.status_code == 200, started.text
    profile_id = UUID(started.json()["connection_id"])
    assert _match(await raw_client.get(f"{ROOT}/{profile_id}")) == _match(started)

    path = f"{ROOT}/{profile_id}"
    target = f"{BINDINGS}/tool/{profile_id}"
    for method, url, data in [
        ("POST", path + "/complete", INPUT),
        ("POST", path + "/reconnect", {}),
        ("PATCH", path, {"label": "Other"}),
        ("DELETE", path, None),
        ("PUT", target, {"profile_id": str(profile_id)}),
        ("DELETE", target + "?profile_id=" + str(profile_id), None),
    ]:
        result = await raw_client.request(method, url, headers=_match(started), json=data)
        assert result.status_code == 403, (url, result.text)
        assert result.json()["error"]["code"] == "csrf_mismatch"
    assert _match(await raw_client.get(path)) == _match(started)


async def test_empty_lists_belong_to_their_own_signed_in_user(raw_client: AsyncClient) -> None:
    first = await register_session(raw_client, email="one-user@example.com", name="One")
    first.apply(raw_client)
    version = _match(await raw_client.get(ROOT))
    raw_client.cookies.clear()
    second = await register_session(raw_client, email="two-user@example.com", name="Two")
    second.apply(raw_client)
    current = _match(await raw_client.get(ROOT))
    assert current != version
    _stale(
        await raw_client.post(ROOT + "/start", headers={**version, **second.headers()}, json=LOCAL)
    )
    assert (await raw_client.get(ROOT)).json() == []


async def test_open_form_keeps_its_original_tool_selection_even_if_the_list_is_refetched(
    client: AsyncClient, db: AsyncSession
) -> None:
    await seed_scope(db)
    tool = await _per_user_tool(db)
    first = await client.post(ROOT + "/start", headers=_match(await client.get(ROOT)), json=LOCAL)
    first_path = f"{ROOT}/{first.json()['connection_id']}"
    saved = await client.post(first_path + "/complete", headers=_match(first), json=INPUT)
    target = {"type": "tool", "id": str(tool.id)}
    pending = await client.post(
        ROOT + "/start", headers=_match(saved), json={**LOCAL, "label": "Other", "resource": target}
    )
    selection = await client.put(
        f"{BINDINGS}/tool/{tool.id}",
        json={"profile_id": first.json()["connection_id"]},
        headers=_match(pending),
    )
    assert selection.status_code == 200, selection.text
    refreshed = _match(await client.get(ROOT))
    path = f"{ROOT}/{pending.json()['connection_id']}"
    _stale(await client.post(path + "/complete", headers=refreshed, json=INPUT))
    assert (await client.get(path)).json()["status"] == "pending"
    assert (await client.get(first_path)).json()["used_by"][0]["is_default"]
    assert _match(await client.get(ROOT)) == refreshed
