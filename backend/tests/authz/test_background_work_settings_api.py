"""The company and organization screens run background work without the environment.

What a screen shows (the value that applies, whether its control can be used and why not)
is what the API decides for the same state.
"""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session

from app.config import settings
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    ASYNC_MAX_CONCURRENT,
    ASYNC_MAX_OPEN,
    ASYNC_USER_STARTED,
    CHAT_WORK_NOTIFICATIONS,
)
from app.models.organization import Organization, Tenant
from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID

COMPANY = f"{TENANT}/features"
ORG = f"/api/orgs/{TEST_ORG_ID}/features"
MINE = "/api/me/settings"
TASKS, NOTICES, BY_USER = AGENTS_ASYNC_SUBAGENTS, CHAT_WORK_NOTIFICATIONS, ASYNC_USER_STARTED


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def _put(client: AsyncClient, path: str, key: str, value: bool | str | None):
    etag = (await client.get(path)).headers["ETag"]
    return await client.put(f"{path}/{key}", json={"value": value}, headers={"If-Match": etag})


async def _screen(client: AsyncClient, path: str) -> dict[str, dict[str, Any]]:
    body = (await client.get(path)).json()
    return {row["key"]: row for row in [*body["features"], *body["limits"]]}


async def _mine(client: AsyncClient) -> dict[str, dict[str, Any]]:
    return {row["key"]: row for row in (await client.get(MINE)).json()["settings"]}


def _state(row: dict[str, Any]) -> tuple[Any, ...]:
    return (row["value"], row["blocked_by"], row["reason"], row["allowed_above"])


async def test_new_company_allows_background_work_and_notices_by_default(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    company = await _screen(client, COMPANY)
    mine = await _mine(client)
    for key in (TASKS, NOTICES):
        assert _state(company[key]) == (True, None, None, True)
        assert mine[key]["value"] is True
        assert mine[key]["source"] == "default"


@pytest.mark.parametrize("legacy", [False, True])
async def test_an_administrator_allows_background_work_and_leaves_the_notices_off(
    client: AsyncClient, db: AsyncSession, legacy: bool
) -> None:
    await make_admin(db)
    if legacy:
        tenant = await db.get(Tenant, TEST_TENANT_ID)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "feature_defaults": "legacy"}
        await db.commit()
    else:
        for key in (TASKS, NOTICES):
            assert (await _put(client, COMPANY, key, False)).status_code == 200
    before = await _screen(client, COMPANY)
    assert _state(before[TASKS]) == (False, "company", "company_off", True)
    assert _state(before[NOTICES]) == (False, "company", "company_off", True)

    allowed = await _put(client, COMPANY, TASKS, True)

    assert allowed.status_code == 200, allowed.text
    company = await _screen(client, COMPANY)
    assert _state(company[TASKS]) == (True, None, None, True)
    assert _state(company[NOTICES]) == (False, "company", "company_off", True)
    assert company[BY_USER]["value"] is True
    assert all(company[key]["active"] for key in (ASYNC_MAX_CONCURRENT, ASYNC_MAX_OPEN))
    mine = await _mine(client)
    assert (mine[TASKS]["value"], mine[NOTICES]["value"]) == (True, False)
    assert (await _put(client, COMPANY, TASKS, False)).status_code == 200
    assert (await _put(client, COMPANY, NOTICES, True)).status_code == 200
    mine = await _mine(client)
    assert (mine[TASKS]["value"], mine[NOTICES]["value"]) == (False, True)


async def test_goal_limit_write_locks_tenant_then_organization_like_child_reads(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    locks: list[str] = []

    def record(state: ORMExecuteState) -> None:
        statement = state.statement
        if state.is_select and getattr(statement, "_for_update_arg", None) is not None:
            for table in getattr(statement, "get_final_froms", list)():
                if getattr(table, "name", None) in {"tenants", "organizations"}:
                    locks.append(table.name)

    event.listen(Session, "do_orm_execute", record)
    try:
        changed = await _put(client, ORG, "chat.goals.max_followups", "1")
        assert changed.status_code == 200, changed.text
    finally:
        event.remove(Session, "do_orm_execute", record)
    assert locks[:2] == ["tenants", "organizations"]


async def test_an_organization_turns_off_what_its_company_allows(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    await _put(client, COMPANY, TASKS, True)

    changed = await _put(client, ORG, TASKS, False)

    assert changed.status_code == 200, changed.text
    organization = await _screen(client, ORG)
    assert _state(organization[TASKS]) == (False, "organization", "organization_off", True)
    assert _state(organization[BY_USER]) == (False, "organization", f"requires:{TASKS}", False)
    limit = organization[ASYNC_MAX_CONCURRENT]
    assert (limit["active"], limit["blocked_by"], limit["reason"]) == (
        False,
        "organization",
        f"requires:{TASKS}",
    )
    assert limit["applies_to"] == [TASKS] and limit["value"] == "3"
    refused = await _put(client, ORG, BY_USER, True)
    assert refused.json()["error"]["code"] == "SETTING_EXCEEDS_PARENT"
    assert (await _mine(client))[TASKS]["blocked_by"] == "organization"
    assert _state((await _screen(client, COMPANY))[TASKS]) == (True, None, None, True)


async def test_a_company_going_off_and_on_keeps_what_the_organization_stored(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    await _put(client, COMPANY, TASKS, True)
    assert (await _put(client, ORG, TASKS, True)).status_code == 200
    assert (await _put(client, ORG, BY_USER, False)).status_code == 200
    assert (await _put(client, ORG, ASYNC_MAX_OPEN, "10")).status_code == 200

    assert (await _put(client, COMPANY, TASKS, False)).status_code == 200

    organization = await _screen(client, ORG)
    row = organization[TASKS]
    assert (row["stored"], row["own"]) == (True, True)
    assert _state(row) == (False, "company", "company_off", False)
    assert (organization[BY_USER]["stored"], organization[BY_USER]["blocked_by"]) == (
        False,
        "company",
    )
    limit = organization[ASYNC_MAX_OPEN]
    assert (limit["stored"], limit["active"], limit["blocked_by"]) == ("10", False, "company")
    refused = await _put(client, ORG, TASKS, True)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "SETTING_EXCEEDS_PARENT"
    stored = await db.get(Organization, TEST_ORG_ID, populate_existing=True)
    assert stored is not None
    assert stored.settings["features"] == {TASKS: True, BY_USER: False, ASYNC_MAX_OPEN: "10"}

    assert (await _put(client, COMPANY, TASKS, True)).status_code == 200
    again = await _screen(client, ORG)
    assert _state(again[TASKS]) == (True, None, None, True)
    assert (again[BY_USER]["value"], again[BY_USER]["stored"]) == (False, False)
    assert (again[ASYNC_MAX_OPEN]["value"], again[ASYNC_MAX_OPEN]["active"]) == ("10", True)


async def test_following_the_company_is_kept_while_the_company_changes(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    await _put(client, COMPANY, TASKS, True)
    await _put(client, ORG, TASKS, False)

    assert (await _put(client, ORG, TASKS, None)).status_code == 200

    organization = await _screen(client, ORG)
    assert (organization[TASKS]["stored"], organization[TASKS]["value"]) == (None, True)
    await _put(client, COMPANY, TASKS, False)
    assert (await _screen(client, ORG))[TASKS]["stored"] is None
    await _put(client, COMPANY, TASKS, True)
    organization = await _screen(client, ORG)
    assert (organization[TASKS]["stored"], organization[TASKS]["value"]) == (None, True)


@pytest.mark.parametrize(
    ("flag", "stopped", "running"),
    [
        ("independent_chat_jobs_enabled", TASKS, NOTICES),
        ("chat_work_notifications_enabled", NOTICES, TASKS),
    ],
)
async def test_an_installation_stop_shows_on_both_screens_and_refuses_to_be_overruled(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    stopped: str,
    running: str,
) -> None:
    await make_admin(db)
    await _put(client, COMPANY, TASKS, True)
    await _put(client, COMPANY, NOTICES, True)

    monkeypatch.setattr(settings, flag, False)

    for path in (COMPANY, ORG):
        screen = await _screen(client, path)
        assert _state(screen[stopped]) == (False, "operator", "operator_stop", False), path
        assert screen[running]["value"] is True, path
    refused = await _put(client, COMPANY, stopped, True)
    assert refused.status_code == 422
    monkeypatch.setattr(settings, flag, True)
    assert _state((await _screen(client, COMPANY))[stopped]) == (True, None, None, True)


async def test_a_member_reads_the_same_state_and_cannot_change_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    organization = await db.get(Organization, TEST_ORG_ID)
    assert tenant is not None and organization is not None
    tenant.settings = {**(tenant.settings or {}), "features": {TASKS: True}}
    organization.settings = {**(organization.settings or {}), "features": {TASKS: False}}
    await db.commit()

    screen = await _screen(client, ORG)

    assert _state(screen[TASKS]) == (False, "organization", "organization_off", True)
    assert _state(screen[BY_USER]) == (False, "organization", f"requires:{TASKS}", False)
    assert screen[ASYNC_MAX_OPEN]["active"] is False
    for path, key in ((ORG, TASKS), (ORG, ASYNC_MAX_OPEN), (COMPANY, TASKS)):
        refused = await _put(client, path, key, None)
        assert refused.status_code == 403, (path, key)
        assert refused.json()["error"]["code"] == "permission_required"
    assert await _screen(client, ORG) == screen
