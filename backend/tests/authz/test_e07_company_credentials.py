"""E-07 ``/api/tenants/{id}/credentials``: company shared credentials (6.2, 7.2, S07)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import service as credential_service
from app.models.credential import Credential
from app.services.tenants.versioning import etag
from tests.authz.d04_support import OTHER_ORG_ID, seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e07_support import TENANT, credential, enforced, foreign_tenant, stored
from tests.authz.e09_support import MEMBER, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID

CREDENTIALS = f"{TENANT}/credentials"
SECRET = "sk-company-secret-value"
NEW = {"definition_key": "openai", "name": "사내 키", "data": {"api_key": SECRET}}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def test_member_is_refused(client: AsyncClient) -> None:
    response = await client.get(CREDENTIALS)
    assert response.status_code == 403
    assert (await client.post(CREDENTIALS, json=NEW)).status_code == 403


async def test_admin_creates_a_company_credential_without_echoing_values(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    created = await client.post(CREDENTIALS, json={**NEW, "allowed_org_ids": [str(TEST_ORG_ID)]})
    assert created.status_code == 201, created.text
    assert SECRET not in created.text
    body = created.json()
    assert (body["field_keys"], body["allowed_org_ids"]) == (["api_key"], [str(TEST_ORG_ID)])
    row = await db.get(Credential, UUID(body["id"]))
    assert row is not None
    assert (row.scope, row.tenant_id, row.org_id, row.user_id, row.is_system) == (
        "tenant",
        TEST_TENANT_ID,
        None,
        None,
        True,
    )
    listed = (await client.get(CREDENTIALS)).json()
    assert [item["id"] for item in listed] == [body["id"]] and SECRET not in str(listed)
    assert all(c.id != row.id for c in await credential_service.list_system(db))
    assert await credential_service.get_system(db, row.id) is None
    assert await credential_service.find_system_by_definition(db, "openai") is None
    from app.services.system_credential_resolver import resolve_system_api_key

    assert await resolve_system_api_key(db, "openai") != SECRET
    assert "tenant.credential_create" in [e.action for e in await actions(body["id"])]


async def test_update_designation_and_delete(client: AsyncClient, db: AsyncSession) -> None:
    await make_admin(db)
    body = (await client.post(CREDENTIALS, json=NEW)).json()
    assert body["allowed_org_ids"] == []
    path = f"{CREDENTIALS}/{body['id']}"
    changed = await client.patch(
        path,
        headers={"If-Match": '"' + body["updated_at"] + '"'},
        json={
            "name": "교체",
            "data": {"api_key": "sk-new"},
            "allowed_org_ids": [str(OTHER_ORG_ID)],
        },
    )
    assert changed.status_code == 200, changed.text
    assert (changed.json()["name"], changed.json()["allowed_org_ids"]) == (
        "교체",
        [str(OTHER_ORG_ID)],
    )
    assert (await client.delete(path)).status_code == 204
    assert await db.get(Credential, UUID(body["id"]), populate_existing=True) is None
    assert (await client.patch(path, json={"name": "x"})).status_code == 404


async def test_foreign_credentials_orgs_and_definitions_are_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    foreign = await credential(db, tenant_id=await foreign_tenant(db), key="sk-foreign")
    platform = await credential(db, tenant_id=None)
    for target in (foreign.id, platform.id):
        assert (
            await client.patch(f"{CREDENTIALS}/{target}", json={"name": "x"})
        ).status_code == 404
        assert (await client.delete(f"{CREDENTIALS}/{target}")).status_code == 404
    stranger = await client.post(CREDENTIALS, json={**NEW, "allowed_org_ids": [str(uuid4())]})
    assert stranger.status_code == 404
    unknown = await client.post(CREDENTIALS, json={**NEW, "definition_key": "nope"})
    assert unknown.status_code == 422


async def test_enforced_designation_grants_and_revokes(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    with enforced(test_app, monkeypatch) as store:
        body = (
            await client.post(CREDENTIALS, json={**NEW, "allowed_org_ids": [str(TEST_ORG_ID)]})
        ).json()
        obj = f"credential:{body['id']}"
        assert (f"tenant:{TEST_TENANT_ID}", "tenant", obj) in stored(store)
        assert (f"organization:{TEST_ORG_ID}", "allowed_org", obj) in stored(store)
        assert (f"organization:{TEST_ORG_ID}#member", "consumer", obj) in stored(store)
        cleared = await client.patch(
            f"{CREDENTIALS}/{body['id']}",
            headers={"If-Match": '"' + body["updated_at"] + '"'},
            json={"allowed_org_ids": []},
        )
        assert cleared.status_code == 200, cleared.text
        assert not any(t[2] == obj and t[1] in ("allowed_org", "consumer") for t in stored(store))
        assert (await client.delete(f"{CREDENTIALS}/{body['id']}")).status_code == 204
        assert not any(t[2] == obj for t in stored(store))


SEARCH = f"{TENANT}/search-settings/tavily"


async def test_search_selection_version_and_scope(client: AsyncClient, db: AsyncSession) -> None:
    assert (await client.get(SEARCH)).status_code == 403
    await make_admin(db)
    created = await client.post(
        CREDENTIALS, json={**NEW, "definition_key": "tavily", "allowed_org_ids": [str(TEST_ORG_ID)]}
    )
    assert created.status_code == 201, created.text
    key = created.json()["id"]
    old = await client.get(SEARCH)
    assert old.json()["mode"] is None
    data = {"mode": "bound", "credential_id": key}
    assert (await client.put(SEARCH, json=data)).status_code == 409
    headers = {"If-Match": old.headers["etag"]}
    saved = await client.put(SEARCH, json=data, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["configured"] and saved.json()["designated_org_count"] == 1
    assert SECRET not in saved.text
    stale = await client.put(SEARCH, json=data, headers=headers)
    assert stale.status_code == 409 and "stale_version" in stale.text
    protected = await client.delete(f"{CREDENTIALS}/{key}")
    assert protected.status_code == 409 and "credential_in_use" in protected.text
    assert (
        await client.post(SEARCH + "/probe", json={"credential_id": key, "confirm_cost": True})
    ).status_code == 422


@pytest.mark.parametrize(
    ("status", "outcome"), [(200, "success"), (401, "failed"), (429, "failed"), (None, "unknown")]
)
async def test_paid_probe_one_send(
    client: AsyncClient, db: AsyncSession, monkeypatch, status, outcome
) -> None:
    from sqlalchemy import select

    from app.config import settings
    from app.credentials.tester import CredentialTester, TestResult
    from app.models.execution_contract import CompanyCharge, Reservation

    await make_admin(db)
    monkeypatch.setattr(settings, "research_company_keys", True)
    monkeypatch.setattr(settings, "research_tavily_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {TEST_TENANT_ID: [TEST_ORG_ID]})
    calls = []

    async def fake(self, definition, decrypted_data):
        calls.append(definition.key)
        return TestResult(status == 200, status, SECRET, {})

    monkeypatch.setattr(CredentialTester, "run", fake)
    created = await client.post(
        CREDENTIALS, json={**NEW, "definition_key": "tavily", "allowed_org_ids": [str(TEST_ORG_ID)]}
    )
    key = created.json()["id"]
    old = await client.get(SEARCH)
    saved = await client.put(
        SEARCH,
        headers={"If-Match": old.headers["etag"]},
        json={"mode": "disabled", "unit_price": {"currency": "USD", "amount": "0.01"}},
    )
    assert saved.status_code == 200
    headers = {"Idempotency-Key": "test-only"}
    body = {"credential_id": key, "confirm_cost": True}
    assert (
        await client.post(SEARCH + "/probe", headers=headers, json={**body, "confirm_cost": False})
    ).status_code == 422
    monkeypatch.setattr(settings, "research_tavily_enabled", False)
    assert (await client.post(SEARCH + "/probe", headers=headers, json=body)).is_error
    assert not calls
    monkeypatch.setattr(settings, "research_tavily_enabled", True)
    revision = created.json()["updated_at"]
    consent = {
        **body,
        "expected_revision": revision,
        "expected_price": {"currency": "USD", "amount": "0.01"},
    }
    for invalid in (
        {"expected_revision": "2020-01-01T00:00:00"},
        {"expected_price": {"currency": "USD", "amount": "0.02"}},
    ):
        stale = await client.post(SEARCH + "/probe", headers=headers, json={**consent, **invalid})
        assert stale.status_code == 409
        assert not calls
    for request in (consent, body):
        response = await client.post(SEARCH + "/probe", headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert response.json()["outcome"] == outcome and SECRET not in response.text
    assert calls == ["tavily"]
    assert len((await db.scalars(select(CompanyCharge))).all()) == int(status == 200)
    if status != 200:
        assert await db.scalar(select(Reservation.state)) == "unknown"
    current = await client.get(SEARCH)
    updated = await client.put(
        SEARCH,
        headers={"If-Match": current.headers["etag"]},
        json={"mode": "disabled", "unit_price": {"currency": "USD", "amount": "0.02"}},
    )
    assert updated.status_code == 200
    assert (await client.post(SEARCH + "/probe", headers=headers, json=body)).status_code == 409
    assert calls == ["tavily"]

    tested = await db.get_one(Credential, UUID(key), populate_existing=True)
    assert tested.last_tested_at and tested.last_test_result
    assert tested.last_test_result["outcome"] == outcome
    rotated = await client.patch(
        f"{CREDENTIALS}/{key}",
        headers={"If-Match": etag(tested.updated_at)},
        json={"data": {"api_key": SECRET + "2"}},
    )
    assert rotated.status_code == 200
    current_key = await db.get_one(Credential, UUID(key), populate_existing=True)
    assert current_key.last_tested_at is None and current_key.last_test_result is None
    assert (await client.post(SEARCH + "/probe", headers=headers, json=body)).status_code == 409
    assert calls == ["tavily"]
    assert len((await db.scalars(select(CompanyCharge))).all()) == int(status == 200)


async def test_company_expiry_is_optional_and_can_be_removed(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    end = (datetime.now(UTC).date() + timedelta(days=7)).isoformat()
    created = await client.post(CREDENTIALS, json={**NEW, "expires_on": end})
    assert created.status_code == 201, created.text
    assert created.json()["expires_on"] == end
    path = f"{CREDENTIALS}/{created.json()['id']}"
    renamed = await client.patch(
        path, headers={"If-Match": created.headers["etag"]}, json={"name": "새 이름"}
    )
    assert renamed.json()["expires_on"] == end
    notices = await client.get("/api/notifications")
    assert notices.status_code == 200, notices.text
    notice = next(
        item
        for item in notices.json()["items"]
        if (item.get("target") or {}).get("id") == created.json()["id"]
    )
    assert notice["payload"]["expires_on"] == end
    assert notice["target"]["name"] == "새 이름"
    assert SECRET not in notices.text
    cleared = await client.patch(
        path, headers={"If-Match": renamed.headers["etag"]}, json={"expires_on": None}
    )
    assert cleared.json()["expires_on"] is None
    assert SECRET not in cleared.text
    assert end not in (await client.get("/api/notifications")).text
