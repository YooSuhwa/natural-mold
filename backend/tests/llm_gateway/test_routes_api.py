from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credential import Credential
from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e07_support import (
    TENANT,
    company_model,
    credential,
    foreign_tenant,
    platform_model,
)
from tests.authz.e09_support import MEMBER, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch):
    await seed_scope(db)
    monkeypatch.setattr("app.database.async_session", TestSession)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


def routes(model_id: UUID) -> str:
    return f"{TENANT}/models/{model_id}/routes"


def item(row: Credential, priority: int = 0) -> dict[str, object]:
    return {
        "provider": "openai",
        "credential_id": str(row.id),
        "model_name": "company",
        "priority": priority,
        "enabled": True,
        "base_url": None,
    }


async def test_routes_are_company_catalog_settings(client: AsyncClient, db: AsyncSession) -> None:
    own = await company_model(db, TEST_TENANT_ID)
    path = routes(own.id)
    assert (await client.get(path)).status_code == 403
    assert (await client.put(path, json={"items": []})).status_code == 403
    await make_admin(db)
    other = await foreign_tenant(db)
    foreign = await company_model(db, other, "remote")
    assert (await client.get(routes(foreign.id))).status_code == 404
    assert (await client.get(routes((await platform_model(db)).id))).status_code == 404
    empty = await client.get(path)
    assert empty.status_code == 200 and empty.json()["items"] == []
    headers = {"If-Match": empty.headers["etag"]}
    for bad in [await credential(db, tenant_id=other), await credential(db, tenant_id=None)]:
        invalid = await client.put(path, json={"items": [item(bad)]}, headers=headers)
        assert invalid.status_code == 422
    assert (await client.get(path)).json()["items"] == []


async def test_replace_sorted_routes_etag_audit_and_credential_in_use(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    model = await company_model(db, TEST_TENANT_ID)
    first = await credential(db, tenant_id=TEST_TENANT_ID, key="fixture-a")
    second = await credential(db, tenant_id=TEST_TENANT_ID, key="fixture-b")
    path = routes(model.id)
    prior = await client.get(path)
    headers = {"If-Match": prior.headers["etag"]}
    data = {"items": [item(second, 2), item(first)]}
    assert (await client.put(path, json=data)).status_code == 409
    saved = await client.put(path, json=data, headers=headers)
    assert saved.status_code == 200, saved.text
    assert all(secret not in saved.text for secret in ["fixture-a", "fixture-b"])
    top, bottom = saved.json()["items"]
    assert (top["credential_id"], bottom["credential_id"]) == (str(first.id), str(second.id))
    assert top["row_version"] == 1 and top["live_state"] == "closed"
    assert "tenant.catalog_update" in {entry.action for entry in await actions(model.id)}
    stale = await client.put(path, json={"items": []}, headers=headers)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    still_saved = await client.get(path)
    assert still_saved.json() == saved.json()
    headers = {"If-Match": saved.headers["etag"]}
    update = await client.put(path, json={"items": [item(first, 3)]}, headers=headers)
    assert update.status_code == 200
    [after] = update.json()["items"]
    assert (after["id"], after["row_version"]) == (top["id"], 2)
    used = await client.delete(f"{TENANT}/credentials/{first.id}")
    assert used.status_code == 409
    error = used.json()["error"]
    assert error["code"] == "credential_in_use"
    assert error["details"]["routes"][0]["id"] == top["id"]
    assert (await client.delete(f"{TENANT}/credentials/{second.id}")).status_code == 204
    assert (await client.get(path)).json()["items"] == [after]


async def test_reject_unsuitable_targets_before_replacing(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    model = await company_model(db, TEST_TENANT_ID)
    own = await credential(db, tenant_id=TEST_TENANT_ID)
    path = routes(model.id)
    headers = {"If-Match": (await client.get(path)).headers["etag"]}
    base = item(own)
    for rows in [
        [base, base],
        [{**base, "provider": "anthropic"}],
        [{**base, "model_name": "another"}],
        [{**base, "base_url": "http://example.org/"}],
        [{**base, "base_url": "https://example.org/?secret=example"}],
    ]:
        response = await client.put(path, json={"items": rows}, headers=headers)
        assert response.status_code == 422, response.text
    assert (await client.get(path)).json()["items"] == []


async def test_compatible_route_requires_the_address_registered_on_its_key(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.credentials import tenant_encryption

    await make_admin(db)
    model = await company_model(db, TEST_TENANT_ID)
    own = await credential(db, tenant_id=TEST_TENANT_ID)
    own.definition_key = model.provider = "openai_compatible"
    address = "https://model.example.org/v1"
    await tenant_encryption.seal(own, {"api_key": "fixture-compat", "base_url": address}, db=db)
    await db.commit()
    path = routes(model.id)
    headers = {"If-Match": (await client.get(path)).headers["etag"]}
    target = {**item(own), "provider": model.provider, "base_url": "https://api.example.org/v1"}
    mismatch = await client.put(path, json={"items": [target]}, headers=headers)
    assert mismatch.status_code == 422
    target["base_url"] = address
    saved = await client.put(path, json={"items": [target]}, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["items"][0]["base_url"] == address
    assert "fixture-compat" not in saved.text


async def test_only_authorized_reset_can_clear_the_displayed_failure(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
    from app.llm_gateway.health import RouteHealth

    model = await company_model(db, TEST_TENANT_ID)
    path = routes(model.id)
    reset = f"/api/health/models/{model.id}/reset"
    assert (await client.post(reset)).status_code == 403
    await make_admin(db)
    old = (await client.get(path)).json()["health_version"]
    health = RouteHealth(TestSession)
    route = Route(model.provider, model.model_name, "", model_id=model.id)
    for _ in range(5):
        await health.record(route, Failure(LLMErrorKind.TIMEOUT))
    assert (await client.post(reset)).status_code == 409
    assert (await client.post(reset, headers={"If-Match": f'"{old}"'})).status_code == 409
    before = (await client.get(path)).json()
    assert before["health"]["live_state"] == "open"
    assert before["health"]["last_error_kind"] == "timeout" and before["health"]["open_until"]
    assert before["health_version"] != old
    cleared = await client.post(reset, headers={"If-Match": f'"{before["health_version"]}"'})
    assert cleared.status_code == 204, cleared.text
    assert (await client.get(path)).json()["health"]["live_state"] == "closed"
    assert any(entry.action == "tenant.catalog_update" for entry in await actions(model.id))


async def test_platform_health_shows_live_status_but_tenant_admin_cannot_reset_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
    from app.llm_gateway.health import RouteHealth

    await make_admin(db)
    model = await platform_model(db)
    health = RouteHealth(TestSession)
    route = Route(model.provider, model.model_name, "", model_id=model.id)
    for _ in range(5):
        await health.record(route, Failure(LLMErrorKind.SERVER))
    result = await client.get("/api/health/models")
    assert result.status_code == 200
    view = next(entry for entry in result.json() if entry["target_id"] == str(model.id))
    assert view["live_state"] == "open"
    assert view["open_until"] and view["last_error_kind"] == "server"
    assert (await client.post(f"/api/health/models/{model.id}/reset")).status_code == 403


async def test_company_reset_leaves_platform_key_exclusion_untouched(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
    from app.llm_gateway.health import RouteHealth

    await make_admin(db)
    own = await company_model(db, TEST_TENANT_ID)
    platform = await credential(db, tenant_id=None)
    own.default_credential_id = platform.id
    await db.commit()
    target = Route(own.provider, own.model_name, "", credential_id=platform.id)
    health = RouteHealth(TestSession)
    for _ in range(5):
        await health.record(target, Failure(LLMErrorKind.AUTH, status=401))
    page = (await client.get(routes(own.id))).json()
    assert page["health"]["live_state"] == "closed"
    response = await client.post(
        f"/api/health/models/{own.id}/reset", headers={"If-Match": f'"{page["health_version"]}"'}
    )
    assert response.status_code == 204
    assert (await health.statuses([target]))[0].live_state == "open"
