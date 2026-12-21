from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.approvals.moldy_access import DRAFT
from app.authz.moldy_private import invalidate_private_tabs
from app.config import settings
from app.dependencies import get_current_user
from app.models.login_session import LoginSession
from app.models.moldy import MoldyProfile, MoldyRequest
from app.models.moldy_access import AccessPreference, AccessSession
from app.models.organization import Tenant
from app.services import moldy_access_state
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, make_model, override_get_current_user
from tests.test_moldy_models import change, main_for, totals
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured


async def test_home_exposes_default_without_allocating_or_enabling_full(db, client, configured):
    view = (await client.get(HOME)).json()
    assert view["capabilities"]["access_v1"] is True
    assert view["access"]["preferred"] == view["access"]["effective"] == "standard"
    assert not view["access"]["options"]["full"]["enabled"]
    assert await db.scalar(select(func.count()).select_from(MoldyProfile)) == 0


async def test_first_read_only_has_no_bundle_and_remains_read_only(db, client, configured):
    data = {**request(), "initial_access": "read_only"}
    response = await client.post(SESSIONS, json=data)
    assert response.status_code == 200, response.text
    view = (await client.get(HOME)).json()
    assert view["access"]["effective"] == "read_only"
    assert view["access"]["revision"] == response.json()["access_revision"]
    assert (await db.scalars(select(MoldyProfile))).one().bundle_version is None
    assert (await client.post(SESSIONS, json=data)).json() == response.json()
    for intent in ("upload", "prepare_documents"):
        result = await client.post(SESSIONS, json={**request(), "intent": intent})
        assert result.status_code == 403, result.text
    assert (await db.scalars(select(MoldyProfile))).one().bundle_version is None


ACCESS = "/api/moldy/access"
PREVIEW = ACCESS + "/preview"


def scope(view):
    return {
        "main": main_for(view),
        "conversation_id": view["execution_conversation_id"],
        "expected_revision": view["access"]["revision"],
    }


def command(view, mode="read_only", **extras):
    return {**scope(view), "mode": mode, "request_id": str(uuid4()), **extras}


async def fresh(client):
    response = await client.get(HOME)
    assert response.status_code == 200, response.text
    return response.json()


async def prepare(client, view):
    response = await client.post(PREVIEW, json={**scope(view), "action_ids": [DRAFT]})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    return command(view, "full", action_ids=payload["action_ids"], preview_id=payload["preview_id"])


async def apply(client, update):
    response = await client.put(ACCESS, json=update)
    assert response.status_code == 200, response.text
    assert response.json()["request_id"] == update["request_id"]
    assert response.headers["cache-control"] == "no-store"
    return response.json()["access"]


async def company_mode(db, mode):
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        **tenant.settings,
        "guardrails": {"mode": "open", "tool_risk": {"write_internal": mode}},
    }
    await db.commit()


@pytest.fixture
async def accounts(db, test_app, monkeypatch, configured):
    identities = [
        LoginSession(user_id=TEST_USER_ID, expires_at=datetime.now(UTC) + timedelta(hours=5))
        for _ in range(2)
    ]
    db.add_all(identities)
    await db.commit()
    logins = [x.id for x in identities]

    async def user():
        return replace(await override_get_current_user(), login_session_id=logins[0])

    monkeypatch.setitem(test_app.dependency_overrides, get_current_user, user)
    return logins


@pytest.fixture
async def ready(accounts, db, client):
    await company_mode(db, "approval_relaxable")
    response = await client.post(SESSIONS, json=request())
    assert response.status_code == 200, response.text
    view = await fresh(client)
    assert view["access"]["options"]["full"]["enabled"]
    return view


async def test_standard_requires_separate_opt_in_and_no_implicit_upgrade(accounts, client, db):
    await client.post(SESSIONS, json=request())
    view = await fresh(client)
    assert view["access"]["options"]["full"] == {"enabled": False, "reason": "policy"}
    denied = await client.post(PREVIEW, json={**scope(view), "action_ids": [DRAFT]})
    assert denied.status_code == 403
    assert (await client.put(ACCESS, json=command(view, "full"))).status_code == 422
    assert (await client.put(ACCESS, json=command(view, "bogus"))).status_code == 422
    assert (
        await client.post(SESSIONS, json={**request(), "initial_access": "full"})
    ).status_code == 422
    assert await db.scalar(select(func.count()).select_from(AccessSession)) == 0


async def test_preview_cancel_replay_and_read_only_terminate_other_logins(
    db, client, ready, accounts
):
    baseline = await totals(db)
    body = await prepare(client, ready)
    assert (await fresh(client))["access"] == ready["access"]
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AccessSession)
            .where(AccessSession.confirmed_at.is_not(None))
        )
        == 0
    )
    after = await apply(client, body)
    assert after["effective"] == "full"
    assert after["preferred"] == "standard"
    assert after["expires_at"]
    assert (await apply(client, body)) == after
    assert (await client.put(ACCESS, json={**body, "request_id": str(uuid4())})).status_code == 409
    assert (
        await client.put(ACCESS, json={**body, "action_ids": ["execute_in_skill"]})
    ).status_code == 409
    accounts.reverse()
    other = await fresh(client)
    assert other["access"]["effective"] == "standard"
    assert (await client.put(ACCESS, json=body)).status_code == 409
    await apply(client, await prepare(client, other))
    assert (await apply(client, command(await fresh(client))))["effective"] == "read_only"
    accounts.reverse()
    read = await fresh(client)
    assert read["access"]["effective"] == "read_only"
    assert (await apply(client, body)) == read["access"]
    assert (
        await client.put(
            ACCESS, json=command(read, "full", preview_id=body["preview_id"], action_ids=[DRAFT])
        )
    ).status_code == 403
    new = await apply(client, command(read, "standard"))
    assert new["effective"] == "standard"
    assert await totals(db) == baseline
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AccessSession)
            .where(AccessSession.revoked_at.is_(None))
        )
        == 0
    )


async def test_revision_conflicts_do_not_make_the_losing_change(client, db, ready):
    first, second = command(ready), await prepare(client, ready)
    result = await apply(client, first)
    assert (await client.put(ACCESS, json=second)).status_code == 409
    assert (await fresh(client))["access"] == result
    assert (
        await db.scalar(
            select(func.count()).select_from(MoldyRequest).where(MoldyRequest.operation == "access")
        )
        == 1
    )
    assert (await db.scalars(select(AccessPreference))).one().read_epoch == 1


async def test_clock_edges_and_replay_cannot_extend_expiry(client, db, monkeypatch, ready):
    at = datetime.now(UTC)
    monkeypatch.setattr(moldy_access_state, "now", lambda: at)
    expired = await prepare(client, ready)
    at += timedelta(minutes=5)
    assert (await client.put(ACCESS, json=expired)).status_code == 409
    body = await prepare(client, ready)
    at += timedelta(minutes=5, microseconds=-1)
    approved = await apply(client, body)
    at += timedelta(minutes=30, microseconds=-1)
    assert (await apply(client, body)) == approved
    at += timedelta(microseconds=1)
    result = await apply(client, body)
    assert result["effective"] == "standard"
    assert result["reason"] == "expired"
    assert (await fresh(client))["access"] == result
    assert (await apply(client, await prepare(client, await fresh(client))))["effective"] == "full"


async def test_login_lifetime_and_org_switch_are_checked_on_every_read(client, ready, db, accounts):
    login = await db.get_one(LoginSession, accounts[0])
    login.expires_at = datetime.now(UTC) + timedelta(minutes=7)
    await db.commit()
    body = await prepare(client, ready)
    approved = await apply(client, body)
    assert datetime.fromisoformat(approved["expires_at"]) == login.expires_at
    await invalidate_private_tabs(db, TEST_USER_ID, login.id)
    await db.commit()
    assert (await fresh(client))["access"]["effective"] == "standard"
    assert (await client.put(ACCESS, json=body)).status_code == 409


async def test_selected_tool_and_bound_session_cannot_be_replaced(ready, accounts, client):
    assert (
        await client.post(PREVIEW, json={**scope(ready), "action_ids": ["write_file"]})
    ).status_code == 422
    body = await prepare(client, ready)
    assert (
        await client.put(ACCESS, json={**body, "action_ids": ["execute_in_skill"]})
    ).status_code == 422
    accounts.reverse()
    assert (
        await client.put(ACCESS, json={**body, **scope(await fresh(client))})
    ).status_code == 404
    assert (
        await client.put(ACCESS, json={**body, "conversation_id": str(uuid4())})
    ).status_code == 404


@pytest.mark.parametrize("field", ["account_id", "target_id", "destination", "action_version"])
async def test_web_cannot_replace_server_selected_copy_scope(db, client, ready, field):
    update = await prepare(client, ready)
    supplied = {field: str(uuid4())}
    preview = {**scope(ready), "action_ids": [DRAFT], **supplied}
    assert (await client.post(PREVIEW, json=preview)).status_code == 422
    assert (await client.put(ACCESS, json={**update, **supplied})).status_code == 422
    assert (await fresh(client))["access"] == ready["access"]
    assert await db.scalar(select(AccessSession.confirmed_at)) is None
    assert (await apply(client, update))["effective"] == "full"


@pytest.mark.parametrize(
    ("field", "revision"),
    [("DRAFT_DESTINATION", "another-workspace"), ("DRAFT_VERSION", "private-text-next")],
)
async def test_new_copy_scope_needs_a_fresh_preview(client, ready, monkeypatch, field, revision):
    update = await prepare(client, ready)
    monkeypatch.setattr(moldy_access_state, field, revision)
    current = await fresh(client)
    assert current["access"]["revision"] != ready["access"]["revision"]
    for attempt in (update, {**update, **scope(current)}):
        assert (await client.put(ACCESS, json=attempt)).status_code == 409
    assert (await fresh(client))["access"]["effective"] == "standard"
    assert (await apply(client, await prepare(client, current)))["effective"] == "full"


async def test_stricter_company_and_model_changes_invalidate_approval(client, db, ready):
    body = await prepare(client, ready)
    await company_mode(db, "block")
    assert (await client.put(ACCESS, json=body)).status_code == 409
    assert (await fresh(client))["access"]["effective"] == "standard"
    await company_mode(db, "approval_relaxable")
    model = await make_model(db, model_name="moldy-second")
    await db.commit()
    view = await fresh(client)
    await apply(client, await prepare(client, view))
    selection = change(await fresh(client), model.id)
    assert (await client.post(SESSIONS, json=selection)).status_code == 200
    assert (await fresh(client))["access"]["effective"] == "standard"


async def test_emergency_switch_and_ui_rollback_keep_read_restriction(client, ready, monkeypatch):
    await apply(client, await prepare(client, ready))
    monkeypatch.setattr(settings, "moldy_full_access_enabled", False)
    view = await fresh(client)
    assert view["access"]["effective"] == "standard"
    assert not view["access"]["options"]["full"]["enabled"]
    await apply(client, command(view))
    monkeypatch.setattr(settings, "moldy_access_ui_enabled", False)
    read = await fresh(client)
    assert not read["capabilities"]["access_v1"]
    assert read["access"]["effective"] == "read_only"
    assert (await client.post(SESSIONS, json={**request(), "intent": "upload"})).status_code == 403


async def test_legacy_main_and_independent_sessions_do_not_overwrite_preferences(client, db, ready):
    pref = (await db.scalars(select(AccessPreference))).one()
    await db.delete(pref)
    await db.commit()
    legacy = await fresh(client)
    assert legacy["access"]["effective"] == "standard"
    assert await db.scalar(select(func.count()).select_from(AccessPreference)) == 0
    await apply(client, command(legacy))
    assert (
        await client.post(SESSIONS, json={**request(), "initial_access": "standard"})
    ).status_code == 409
    separate = {"mode": "separate", "intent": "send", "request_id": str(uuid4())}
    assert (
        await client.post(SESSIONS, json={**separate, "initial_access": "read_only"})
    ).status_code == 422
    assert "access_revision" not in (await client.post(SESSIONS, json=separate)).json()
    assert (await fresh(client))["access"]["preferred"] == "read_only"


async def test_first_request_or_lost_session_reply_never_picks_up_a_later_full_grant(client, ready):
    data = {**request(), "initial_access": "standard"}
    original = await client.post(SESSIONS, json=data)
    assert original.status_code == 200
    await apply(client, await prepare(client, ready))
    for payload in (data, {**request(), "initial_access": "standard"}):
        response = await client.post(SESSIONS, json=payload)
        assert response.status_code == 409, response.text
        assert "ACCESS_CHANGED" in response.text
    assert (await fresh(client))["access"]["effective"] == "full"


async def test_initial_read_reply_never_recovers_as_standard_after_another_tab_changes_it(
    client, configured
):
    data = {**request(), "initial_access": "read_only"}
    assert (await client.post(SESSIONS, json=data)).status_code == 200
    await apply(client, command(await fresh(client), "standard"))
    assert (await client.post(SESSIONS, json=data)).status_code == 409
