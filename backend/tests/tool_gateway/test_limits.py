from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.tools.registry import registry
from tests.authz.d04_support import add_server, seed_scope
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.tool_gateway.test_executors import _registered

POLICIES = f"{TENANT}/guardrails/tool-policies"


async def _set_limit(client: AsyncClient, key: str, value: Any) -> Any:
    version = (await client.get(POLICIES)).headers["etag"]
    return await client.put(
        f"{POLICIES}/{key}",
        headers={"If-Match": version},
        json={"max_calls_per_minute": value},
    )


@pytest.mark.parametrize("invalid", [0, -1, True, "3", 1.5, 2**31])
async def test_only_positive_integer_limits_are_saved(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, invalid: Any
) -> None:
    await seed_scope(db)
    await make_admin(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        rejected = await _set_limit(client, "builtin:web_search", invalid)
        assert rejected.status_code == 422, rejected.text
        assert (await client.get(POLICIES)).json()["policies"] == []


async def test_the_largest_call_limit_survives_a_rejected_increase(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await seed_scope(db)
    await make_admin(db)
    key = "builtin:web_search"
    maximum = 2**31 - 1
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await _set_limit(client, key, maximum)
        assert saved.status_code == 200, saved.text
        assert saved.json()["policy"]["max_calls_per_minute"] == maximum
        rejected = await _set_limit(client, key, maximum + 1)
        assert rejected.status_code == 422, rejected.text
        policies = (await client.get(POLICIES)).json()["policies"]
        policy = next(item for item in policies if item["resource_key"] == key)
        assert policy["max_calls_per_minute"] == maximum


async def test_a_limit_alone_is_audited_and_clearable(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await seed_scope(db)
    _, tool = await add_server(db, name="Mail")
    await make_admin(db)
    key = f"mcp:{tool.id}"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await _set_limit(client, key, 15)
        assert saved.status_code == 200, saved.text
        assert saved.json()["policy"]["max_calls_per_minute"] == 15
        [policy] = (await client.get(POLICIES)).json()["policies"]
        assert policy["max_calls_per_minute"] == 15
        assert (await _set_limit(client, key, None)).json()["policy"] is None
    created, removed = [
        e.event_metadata for e in await actions(key) if e.action == "resource_policy.updated"
    ]
    assert created is not None and removed is not None
    assert created["after"]["max_calls_per_minute"] == 15
    assert removed["before"]["max_calls_per_minute"] == 15
    assert removed["after"] is None


@pytest.mark.parametrize("executors", ["mcp,http,builtin,workflow", "mcp,builtin,workflow"])
async def test_tool_stop_blocks_dispatch_until_admin_release(
    client: AsyncClient,
    db: AsyncSession,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    executors: str,
) -> None:
    monkeypatch.setattr(settings, "tool_gateway_executors", executors)
    tool, _ = await _registered(db)
    key = f"tool:{tool.id}"
    sent: list[str] = []

    async def invoke(ctx: Any) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": {"count": 7}}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    body = {"scope_type": "tool", "resource_key": key, "reason": "점검"}
    route = "/api/emergency-stops"
    run = f"/api/tools/{tool.id}/run"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        assert (await client.post(route, json=body)).status_code == 404
        assert (await client.get(route, params={"resource_key": key})).status_code == 404
        await make_admin(db)
        read = await client.get(route, params={"resource_key": key})
        response = await client.post(route, json=body, headers={"If-Match": read.headers["etag"]})
        assert response.status_code == 201, response.text
        stopped = response.json()
        assert stopped["resource_key"] == key
        assert stopped["scope_id"] == str(uuid5(NAMESPACE_URL, key))
        assert (await client.post(route, json=body)).json()["id"] == stopped["id"]
        denied = (await client.post(run)).json()
        assert not denied["success"] and "긴급 중지" in denied["error"]
        assert not sent
        release = f"{route}/{stopped['id']}/release"
        assert (await client.post(release, json={"reason": "점검 완료"})).status_code == 200
        assert (await client.post(run)).json()["success"]
        assert sent == ["https://inventory.example.test/count"]


async def test_tool_stop_requires_the_current_version_only_for_a_new_stop(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await seed_scope(db)
    await make_admin(db)
    route = "/api/emergency-stops"
    key = "builtin:web_search"
    query = {"resource_key": key, "tenant_id": str(TEST_TENANT_ID)}
    body = {"scope_type": "tool", "resource_key": key, "reason": "점검"}
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        foreign = await client.get(route, params={**query, "tenant_id": str(uuid4())})
        assert foreign.status_code == 404 and "etag" not in foreign.headers
        read = await client.get(route, params=query)
        assert read.status_code == 200 and read.json() == {"items": []}
        initial = read.headers["etag"]
        other = await client.get(route, params={**query, "resource_key": "builtin:web_scraper"})
        for headers in ({}, {"If-Match": "*"}, {"If-Match": other.headers["etag"]}):
            rejected = await client.post(route, headers=headers, json=body)
            assert (
                rejected.status_code == 409 and rejected.json()["error"]["code"] == "stale_version"
            )
        assert not (await client.get(route, params=query)).json()["items"]

        created = await client.post(route, headers={"If-Match": initial}, json=body)
        assert created.status_code == 201, created.text
        stop = created.json()
        active = created.headers["etag"]
        assert (
            active != initial and (await client.get(route, params=query)).headers["etag"] == active
        )
        assert (await client.get(route, params={"resource_key": "builtin:web_scraper"})).headers[
            "etag"
        ] == other.headers["etag"]
        for headers in ({}, {"If-Match": "bad"}, {"If-Match": initial}):
            duplicate = await client.post(route, headers=headers, json={**body, "reason": "중복"})
            assert duplicate.status_code == 201 and duplicate.headers["etag"] == active
            assert duplicate.json()["id"] == stop["id"] and duplicate.json()["reason"] == "점검"

        released = await client.post(f"{route}/{stop['id']}/release", json={"reason": "점검 완료"})
        assert released.status_code == 200
        for previous in (initial, active):
            stale = await client.post(route, headers={"If-Match": previous}, json=body)
            assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
        latest = await client.get(route, params=query)
        assert latest.json() == {"items": []}
        assert latest.headers["etag"] == released.headers["etag"]
        again = await client.post(route, headers={"If-Match": latest.headers["etag"]}, json=body)
        assert again.status_code == 201 and again.json()["id"] != stop["id"]
        assert again.headers["etag"] != latest.headers["etag"]
        history = await client.get(route, params={**query, "active": "false"})
        assert [item["status"] for item in history.json()["items"]] == ["active", "released"]
    assert [entry.action for entry in await actions(stop["scope_id"])] == [
        "emergency_stop.apply",
        "emergency_stop.release",
        "emergency_stop.apply",
    ]


async def test_tool_stop_is_scoped_to_the_reviewing_company_and_signed_in_user(
    raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings
    from tests.conftest import register_session

    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant")
    monkeypatch.setattr(settings, "registration_policy", "personal_tenant")
    route = "/api/emergency-stops"
    key = "builtin:web_search"
    query = {"resource_key": key}
    body = {"scope_type": "tool", "resource_key": key, "reason": "점검"}
    first = await register_session(raw_client, email="first@example.com", name="First")
    first_version = (await raw_client.get(route, params=query)).headers["etag"]
    missing = await raw_client.post(route, headers={"If-Match": first_version}, json=body)
    assert missing.status_code == 403 and missing.json()["error"]["code"] == "csrf_mismatch"
    raw_client.cookies.clear()
    second = await register_session(raw_client, email="second@example.com", name="Second")
    second_version = (await raw_client.get(route, params=query)).headers["etag"]
    assert second_version != first_version
    mismatch = await raw_client.post(
        route, headers={**second.headers(), "If-Match": first_version}, json=body
    )
    assert mismatch.status_code == 409 and mismatch.json()["error"]["code"] == "stale_version"
    stopped = await raw_client.post(
        route, headers={**second.headers(), "If-Match": second_version}, json=body
    )
    assert stopped.status_code == 201, stopped.text
    first.apply(raw_client)
    state = await raw_client.get(route, params=query)
    assert state.headers["etag"] == first_version and state.json()["items"] == []


async def test_trial_runs_share_the_limit_and_clearing_it_restores_dispatch(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import Mock

    tool, _ = await _registered(db)
    key = f"tool:{tool.id}"
    sent: list[str] = []
    fixed = Mock()
    fixed.now.return_value = datetime(2026, 12, 1, tzinfo=UTC)
    monkeypatch.setattr("app.tool_gateway.limits.datetime", fixed)

    async def invoke(ctx: Any) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": {"count": 7}}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    run = f"/api/tools/{tool.id}/run"
    await make_admin(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await _set_limit(client, key, 1)
        assert saved.status_code == 200, saved.text
        assert (await client.post(run)).json()["success"]
        refused = (await client.post(run)).json()
        assert not refused["success"] and "분당 호출 한도" in refused["error"]
        assert sent == ["https://inventory.example.test/count"]
        assert (await _set_limit(client, key, None)).json()["policy"] is None
        assert (await client.post(run)).json()["success"]


async def test_only_the_limited_tool_waits_until_the_next_minute(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock

    limited, _ = await _registered(db)
    other, _ = await _registered(db)
    other.parameters = {"method": "GET", "url": "https://inventory.example.test/stock"}
    await db.commit()
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    monkeypatch.setattr("app.tool_gateway.limits.datetime", clock)

    async def invoke(ctx: Any) -> dict[str, Any]:
        return {"http_status": 200, "body": ctx.parameters["url"]}

    monkeypatch.setattr(registry.require(limited.definition_key), "runner", invoke)
    await make_admin(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        saved = await _set_limit(client, f"tool:{limited.id}", 1)
        assert saved.status_code == 200, saved.text
        route = f"/api/tools/{limited.id}/run"
        assert (await client.post(route)).json()["success"]
        assert "분당 호출 한도" in (await client.post(route)).json()["error"]
        allowed = (await client.post(f"/api/tools/{other.id}/run")).json()
        assert allowed["success"] and allowed["result"]["body"].endswith("/stock")
        clock.now.return_value += timedelta(seconds=1)
        recovered = (await client.post(route)).json()
        assert recovered["success"] and recovered["result"]["body"].endswith("/count")
        assert "분당 호출 한도" in (await client.post(route)).json()["error"]
