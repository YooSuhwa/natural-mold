"""Feature settings over HTTP: company and organization screens, the user's own settings."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.office_access import office_writable
from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import NotFoundError
from app.feature_settings import (
    CHAT_RUNNING_ENTER,
    CHAT_STEER,
    CHAT_WORKSPACE,
    PROJECTS_ROOMS,
    ROOM_OFFICE,
    ROOM_PROFILE_PHOTOS,
    WORKSPACE_IDLE_SECONDS,
)
from app.models.organization import Organization, Tenant
from app.models.user import User
from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TEST_USER_ID

COMPANY = f"{TENANT}/features"
ORG = f"/api/orgs/{TEST_ORG_ID}/features"
MINE = "/api/me/settings"


@pytest.mark.parametrize("accepting", [True, False])
async def test_my_settings_reports_inbox_installation_switch(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, accepting: bool
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", accepting)
    response = await client.get(MINE)
    assert response.status_code == 200
    assert response.json()["inbox_agent_sources_enabled"] is accepting


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


def _steer(body: dict) -> dict:
    return next(row for row in body["features"] if row["key"] == CHAT_STEER)


async def _put(client: AsyncClient, path: str, value: bool | str | None, key: str = CHAT_STEER):
    etag = (await client.get(path)).headers["ETag"]
    return await client.put(f"{path}/{key}", json={"value": value}, headers={"If-Match": etag})


async def test_a_member_sees_previous_company_defaults(
    client: AsyncClient, db: AsyncSession
) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {"feature_defaults": "legacy"}
    await db.commit()
    response = await client.get(COMPANY)

    assert response.status_code == 200, response.text
    assert _steer(response.json()) == {
        "key": CHAT_STEER,
        "value": False,
        "source": "default",
        "blocked_by": "company",
        "reason": "company_off",
        "stored": None,
        "own": False,
        "allowed_above": True,
    }
    assert response.json()["history"] == []


async def test_room_profile_photos_use_an_organization_boolean_under_the_company_setting(
    client: AsyncClient, db: AsyncSession
) -> None:
    key = ROOM_PROFILE_PHOTOS
    assert (await _put(client, ORG, False, key)).status_code == 403
    await make_admin(db)
    assert (await _put(client, ORG, "false", key)).status_code == 422
    for value in (False, True):
        changed = await _put(client, ORG, value, key)
        assert changed.status_code == 200, changed.text
        row = next(item for item in changed.json()["features"] if item["key"] == key)
        assert row["stored"] is value and row["value"] is value

    assert (await _put(client, COMPANY, False, key)).status_code == 200
    view = await client.get(ORG)
    row = next(item for item in view.json()["features"] if item["key"] == key)
    assert row["value"] is False and row["blocked_by"] == "company"


async def test_room_visibility_follows_the_company_setting_in_the_user_session(
    client: AsyncClient, db: AsyncSession
) -> None:
    async def room_enabled() -> bool:
        response = await client.get(MINE)
        assert response.status_code == 200
        item = next(row for row in response.json()["settings"] if row["key"] == PROJECTS_ROOMS)
        return item["value"]

    assert await room_enabled() is True
    assert (await _put(client, COMPANY, True, PROJECTS_ROOMS)).status_code == 403
    await make_admin(db)
    assert (await _put(client, COMPANY, True, PROJECTS_ROOMS)).status_code == 200
    assert await room_enabled() is True
    assert (await _put(client, COMPANY, False, PROJECTS_ROOMS)).status_code == 200
    assert await room_enabled() is False


async def test_office_inherits_rollout_and_closes_during_either_operator_stop(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = OrgContext(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID)
    await make_admin(db)
    assert await office_writable(db, context) is True
    assert (await _put(client, COMPANY, False, PROJECTS_ROOMS)).status_code == 200
    assert (await _put(client, COMPANY, False, ROOM_OFFICE)).status_code == 200
    with pytest.raises(NotFoundError):
        await office_writable(db, context)
    assert (await _put(client, COMPANY, True, ROOM_OFFICE)).status_code == 200
    current = (await client.get(MINE)).json()["settings"]
    assert next(item["value"] for item in current if item["key"] == ROOM_OFFICE) is True
    assert await office_writable(db, context) is False
    assert (await _put(client, COMPANY, True, PROJECTS_ROOMS)).status_code == 200
    assert await office_writable(db, context) is True
    assert (await _put(client, ORG, False, ROOM_OFFICE)).status_code == 200
    with pytest.raises(NotFoundError):
        await office_writable(db, context)
    assert (await _put(client, ORG, None, ROOM_OFFICE)).status_code == 200

    for flag in ("projects_rooms_enabled", "projects_rooms_office_enabled"):
        with monkeypatch.context() as patch:
            patch.setattr(settings, flag, False)
            with pytest.raises(NotFoundError):
                await office_writable(db, context)
            current = (await client.get(MINE)).json()["settings"]
            stopped = {item["key"] for item in current if item["reason"] == "operator_stop"}
            assert ROOM_OFFICE in stopped
            assert (PROJECTS_ROOMS in stopped) == (flag == "projects_rooms_enabled")
    assert await office_writable(db, context) is True


async def test_room_budget_defaults_apply_to_all_targets_when_rooms_are_enabled(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = {
        "projects.rooms.max_assignments": "8",
        "projects.rooms.max_concurrent_runs": "2",
        "projects.rooms.max_runs": "32",
        "projects.rooms.max_auto_runs": "5",
        "projects.rooms.max_elapsed_seconds": "86400",
        "projects.rooms.max_request_cost_usd": "5",
        "projects.rooms.max_spend_usd": "50",
    }
    await make_admin(db)
    assert (await _put(client, COMPANY, False, PROJECTS_ROOMS)).status_code == 200
    inactive = (await client.get(ORG)).json()
    limits = {row["key"]: row for row in inactive["limits"]}
    call_limits = {
        "projects.rooms.max_elapsed_seconds",
        "projects.rooms.max_request_cost_usd",
        "projects.rooms.max_spend_usd",
    }
    for key in defaults:
        assert limits[key]["active"] is (key in call_limits)
        assert limits[key]["reason"] == (None if key in call_limits else "requires:projects.rooms")

    enabled = await _put(client, COMPANY, True, PROJECTS_ROOMS)
    assert enabled.status_code == 200, enabled.text
    organization = await client.get(ORG)
    assert organization.status_code == 200, organization.text
    for view in (enabled.json(), organization.json()):
        limits = {row["key"]: row for row in view["limits"]}
        for key, default in defaults.items():
            row = limits[key]
            assert (row["value"], row["source"], row["active"]) == (default, "default", True)
            assert row["applies_to"] == [PROJECTS_ROOMS]
            assert default in row["choices"]
        switches = {row["key"]: row for row in view["features"]}
        assert switches["projects.rooms.allow_unmeasured_cost"]["value"] is True

    disabled = await _put(client, COMPANY, False, PROJECTS_ROOMS)
    assert disabled.status_code == 200, disabled.text
    switches = {row["key"]: row for row in (await client.get(ORG)).json()["features"]}
    assert switches[PROJECTS_ROOMS]["value"] is False
    cost_policy = switches["projects.rooms.allow_unmeasured_cost"]
    assert cost_policy["value"] is True and cost_policy["allowed_above"] is True
    tightened = await _put(client, ORG, False, "projects.rooms.allow_unmeasured_cost")
    assert tightened.status_code == 200, tightened.text
    mine = {row["key"]: row for row in (await client.get(MINE)).json()["settings"]}
    assert mine["projects.rooms.allow_unmeasured_cost"]["value"] is False
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    limits = {row["key"]: row for row in (await client.get(ORG)).json()["limits"]}
    for key in call_limits:
        assert limits[key]["active"] is False and limits[key]["blocked_by"] == "operator"


async def test_room_budget_tightening_applies_over_saved_organization_settings(
    client: AsyncClient, db: AsyncSession
) -> None:
    assignments = "projects.rooms.max_assignments"
    unmeasured = "projects.rooms.allow_unmeasured_cost"
    await make_admin(db)
    assert (await _put(client, COMPANY, True, PROJECTS_ROOMS)).status_code == 200
    assert (await _put(client, ORG, "8", assignments)).status_code == 200
    assert (await _put(client, ORG, True, unmeasured)).status_code == 200

    assert (await _put(client, COMPANY, "2", assignments)).status_code == 200
    assert (await _put(client, COMPANY, False, unmeasured)).status_code == 200

    organization = (await client.get(ORG)).json()
    cap = next(row for row in organization["limits"] if row["key"] == assignments)
    assert (cap["value"], cap["source"], cap["stored"]) == ("2", "company", "8")
    assert "2" in cap["choices"] and "8" not in cap["choices"]
    switch = next(row for row in organization["features"] if row["key"] == unmeasured)
    assert (switch["stored"], switch["value"], switch["allowed_above"]) == (True, False, False)
    mine = {row["key"]: row for row in (await client.get(MINE)).json()["settings"]}
    assert (mine[assignments]["value"], mine[unmeasured]["value"]) == ("2", False)

    wider = await _put(client, ORG, "8", assignments)
    assert wider.status_code == 422
    assert wider.json()["error"]["code"] == "limit_exceeds_parent"
    rejected = await _put(client, ORG, True, unmeasured)
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "SETTING_EXCEEDS_PARENT"


async def test_a_foreign_company_is_404_and_a_member_cannot_change(client: AsyncClient) -> None:
    assert (await client.get(f"/api/tenants/{uuid4()}/features")).status_code == 404

    refused = await _put(client, COMPANY, True)

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "permission_required"


async def test_a_company_admin_turns_it_on_with_a_version_and_a_record(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    before = await client.get(COMPANY)
    stale = await client.put(
        f"{COMPANY}/{CHAT_STEER}", json={"value": True}, headers={"If-Match": '"x"'}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_version"

    changed = await _put(client, COMPANY, True)

    assert changed.status_code == 200, changed.text
    assert changed.headers["ETag"] != before.headers["ETag"]
    row = _steer(changed.json())
    assert (row["value"], row["source"], row["stored"], row["blocked_by"]) == (
        True,
        "company",
        True,
        None,
    )
    [entry] = changed.json()["history"]
    assert (entry["key"], entry["before"], entry["after"], entry["actor_email"]) == (
        CHAT_STEER,
        None,
        True,
        MEMBER.email,
    )
    [event] = [e for e in await actions(TEST_TENANT_ID) if e.action == "feature.setting_update"]
    assert event.outcome == "success" and event.target_type == "tenant"
    assert event.event_metadata == {"key": CHAT_STEER, "before": None, "after": True}
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    await db.refresh(tenant)
    assert tenant.settings["features"] == {CHAT_STEER: True}

    again = await _put(client, COMPANY, True)
    assert again.headers["ETag"] == changed.headers["ETag"]
    assert len(again.json()["history"]) == 1

    cleared = await _put(client, COMPANY, None)
    assert _steer(cleared.json())["stored"] is None
    assert _steer(cleared.json())["value"] is True
    await db.refresh(tenant)
    assert tenant.settings["features"] == {}


async def test_an_operator_stop_does_not_change_what_the_company_itself_says(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", False)

    row = _steer((await client.get(COMPANY)).json())
    inherited = _steer((await client.get(ORG)).json())

    assert (row["value"], row["blocked_by"], row["allowed_above"]) == (False, "operator", False)
    assert (inherited["blocked_by"], inherited["own"], inherited["allowed_above"]) == (
        "operator",
        True,
        False,
    )


async def test_a_setting_the_layer_does_not_have_is_refused(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)

    unknown = await _put(client, COMPANY, True, key="chat.unknown")
    user_only = await _put(client, COMPANY, True, key=CHAT_RUNNING_ENTER)

    assert unknown.status_code == user_only.status_code == 422
    assert unknown.json()["error"]["code"] == "SETTING_UNKNOWN"
    assert (await client.get(COMPANY)).json()["history"] == []


async def test_an_organization_cannot_exceed_the_company(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    assert (await _put(client, COMPANY, False)).status_code == 200
    listed = await client.get(ORG)
    assert listed.status_code == 200, listed.text
    assert _steer(listed.json())["allowed_above"] is False

    refused = await _put(client, ORG, True)

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "SETTING_EXCEEDS_PARENT"
    organization = await db.get(Organization, TEST_ORG_ID)
    assert organization is not None
    await db.refresh(organization)
    assert "features" not in (organization.settings or {})


async def test_an_organization_turns_off_what_the_company_allows(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    assert (await _put(client, COMPANY, True)).status_code == 200
    inherited = _steer((await client.get(ORG)).json())
    assert (inherited["value"], inherited["source"], inherited["stored"]) == (True, "company", None)

    changed = await _put(client, ORG, False)

    assert changed.status_code == 200, changed.text
    row = _steer(changed.json())
    assert (row["value"], row["source"], row["blocked_by"], row["reason"], row["stored"]) == (
        False,
        "organization",
        "organization",
        "organization_off",
        False,
    )
    [entry] = changed.json()["history"]
    assert (entry["before"], entry["after"]) == (None, False)
    [event] = [e for e in await actions(TEST_ORG_ID) if e.action == "feature.setting_update"]
    assert event.org_id == TEST_ORG_ID and event.tenant_id == TEST_TENANT_ID
    assert len((await client.get(COMPANY)).json()["history"]) == 1
    mine = {row["key"]: row for row in (await client.get(MINE)).json()["settings"]}
    assert (mine[CHAT_STEER]["value"], mine[CHAT_STEER]["blocked_by"]) == (False, "organization")


async def test_a_member_reads_the_organization_but_cannot_change_it(client: AsyncClient) -> None:
    listed = await client.get(ORG)
    assert listed.status_code == 200, listed.text
    assert _steer(listed.json())["value"] is True

    refused = await client.put(
        f"{ORG}/{CHAT_STEER}", json={"value": False}, headers={"If-Match": listed.headers["ETag"]}
    )

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "permission_required"
    assert (await client.get(f"/api/orgs/{uuid4()}/features")).status_code == 404


async def test_my_settings_show_what_applies_and_keep_my_choice(
    client: AsyncClient, db: AsyncSession
) -> None:
    response = await client.get(MINE)

    assert response.status_code == 200, response.text
    mine = {row["key"]: row for row in response.json()["settings"]}
    assert mine[CHAT_STEER]["value"] is True and mine[CHAT_STEER]["editable"] is False
    assert mine[CHAT_RUNNING_ENTER] == {
        "key": CHAT_RUNNING_ENTER,
        "value": "queue",
        "source": "default",
        "blocked_by": None,
        "reason": None,
        "choices": ["queue", "steer"],
        "editable": True,
        "stored": None,
    }

    changed = await client.patch(MINE, json={"values": {CHAT_RUNNING_ENTER: "steer"}})

    assert changed.status_code == 200, changed.text
    chosen = {row["key"]: row for row in changed.json()["settings"]}[CHAT_RUNNING_ENTER]
    assert (chosen["value"], chosen["source"], chosen["stored"]) == ("steer", "user", "steer")
    assert (await client.get(MINE)).json() == changed.json()
    user = await db.get(User, TEST_USER_ID)
    assert user is not None
    await db.refresh(user)
    assert user.preferences == {CHAT_RUNNING_ENTER: "steer"}

    cleared = await client.patch(MINE, json={"values": {CHAT_RUNNING_ENTER: None}})
    assert {r["key"]: r for r in cleared.json()["settings"]}[CHAT_RUNNING_ENTER]["value"] == "queue"


async def test_my_settings_refuse_what_is_not_mine_to_choose(
    client: AsyncClient, db: AsyncSession
) -> None:
    for values in ({CHAT_STEER: True}, {CHAT_RUNNING_ENTER: "later"}, {"chat.unknown": "x"}):
        refused = await client.patch(MINE, json={"values": values})
        assert refused.status_code == 422, refused.text
    user = await db.get(User, TEST_USER_ID)
    assert user is not None
    await db.refresh(user)
    assert user.preferences == {}


async def test_operator_stop_rejects_enabling_but_allows_reset(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    assert (await _put(client, COMPANY, True)).status_code == 200
    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    for path in (COMPANY, ORG):
        row = _steer((await client.get(path)).json())
        assert not row["allowed_above"] and not row["value"]
        assert (await _put(client, path, True)).status_code == 422
        assert (await _put(client, path, None)).status_code == 200


async def test_feature_updates_require_json_boolean(client: AsyncClient, db: AsyncSession) -> None:
    await make_admin(db)
    version = (await client.get(COMPANY)).headers["ETag"]
    for invalid in (1, "true"):
        response = await client.put(
            f"{COMPANY}/{CHAT_STEER}", json={"value": invalid}, headers={"If-Match": version}
        )
        assert response.status_code == 422
    assert (await client.get(COMPANY)).json()["history"] == []


async def test_persistent_workspace_keeps_legacy_choice_and_is_bounded_by_operator(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    organization = await db.get(Organization, TEST_ORG_ID)
    assert organization is not None
    organization.settings = {"goal_sandbox_enabled": True}
    await db.commit()
    monkeypatch.setattr(settings, "goal_sandbox_enabled", True)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    monkeypatch.setattr(settings, "goal_sandbox_idle_seconds", 150)

    def workspace(body: dict) -> dict:
        return next(row for row in body["features"] if row["key"] == CHAT_WORKSPACE)

    blocked = workspace((await client.get(ORG)).json())
    assert blocked["stored"] is True and blocked["reason"] == "operator_stop"
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    unready = (await client.get(ORG)).json()
    assert workspace(unready)["value"] is False and workspace(unready)["stored"] is True
    assert workspace(unready)["reason"] == "workspace_not_ready"
    assert workspace(unready)["blocked_by"] is None
    assert workspace(unready)["allowed_above"] is True
    assert all(
        row["blocked_by"] is None
        for row in unready["limits"]
        if row["key"].startswith("chat.workspace.")
    )
    assert not next(row for row in unready["limits"] if row["key"] == WORKSPACE_IDLE_SECONDS)[
        "active"
    ]
    monkeypatch.setattr(
        "app.services.feature_settings_admin.workspace_readiness", lambda: ("ready", 1)
    )
    active = (await client.get(ORG)).json()
    assert workspace(active)["value"] is True
    idle = next(row for row in active["limits"] if row["key"] == WORKSPACE_IDLE_SECONDS)
    assert idle["value"] == "150" and idle["source"] == "operator"
    assert idle["choices"] == ["15", "30", "60", "120"]
    assert (await _put(client, ORG, "300", key=WORKSPACE_IDLE_SECONDS)).status_code == 422
    assert (await _put(client, ORG, "120", key=WORKSPACE_IDLE_SECONDS)).status_code == 200

    reset = await _put(client, ORG, None, key=CHAT_WORKSPACE)
    assert reset.status_code == 200
    assert workspace(reset.json())["stored"] is None and workspace(reset.json())["value"] is False
    await db.refresh(organization)
    assert "goal_sandbox_enabled" not in organization.settings


async def test_update_merges_the_latest_locked_preferences(db: AsyncSession) -> None:
    from sqlalchemy import update

    from app.services.feature_settings_admin import update_my_settings
    from tests.authz.unit_scope_fixture import unit_context

    cached = await db.get(User, TEST_USER_ID)
    assert cached is not None and cached.preferences == {}
    await db.execute(
        update(User)
        .where(User.id == TEST_USER_ID)
        .values(preferences={"other.choice": "saved"})
        .execution_options(synchronize_session=False)
    )
    await update_my_settings(db, MEMBER, unit_context(TEST_USER_ID), {CHAT_RUNNING_ENTER: "steer"})
    await db.refresh(cached)
    assert cached.preferences == {"other.choice": "saved", CHAT_RUNNING_ENTER: "steer"}


async def test_the_workspace_row_says_why_the_measurement_does_not_let_reuse_run(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D2: with the installation switch on, the settings say what the operator still owes."""
    monkeypatch.setattr(settings, "goal_sandbox_enabled", False)
    assert (await client.get(ORG)).json()["workspace"] is None

    monkeypatch.setattr(settings, "goal_sandbox_enabled", True)
    monkeypatch.setattr(settings, "skill_sandbox_image", "worker:latest")
    assert (await client.get(ORG)).json()["workspace"] == {
        "readiness": "image_not_pinned",
        "approved_packages": 0,
    }
    monkeypatch.setattr(settings, "skill_sandbox_image", "sha256:" + "a" * 64)
    monkeypatch.setattr(settings, "goal_sandbox_evidence_path", None)
    assert (await client.get(ORG)).json()["workspace"]["readiness"] == "no_evidence"


async def test_my_settings_keep_showing_my_choice_while_the_organization_has_it_off(
    client: AsyncClient, db: AsyncSession
) -> None:
    """stage4e: a locked setting still says what I saved, so turning it back on restores it."""
    from app.feature_settings import CHAT_PAST_CONVERSATIONS

    user = await db.get(User, TEST_USER_ID)
    organization = await db.get(Organization, TEST_ORG_ID)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert user is not None and organization is not None and tenant is not None
    tenant.settings = {**(tenant.settings or {}), "features": {CHAT_PAST_CONVERSATIONS: True}}
    user.preferences = {CHAT_PAST_CONVERSATIONS: True}
    organization.settings = {
        **(organization.settings or {}),
        "features": {CHAT_PAST_CONVERSATIONS: False},
    }
    await db.commit()

    mine = {row["key"]: row for row in (await client.get(MINE)).json()["settings"]}
    past = mine[CHAT_PAST_CONVERSATIONS]
    assert (past["value"], past["blocked_by"], past["stored"]) == (False, "organization", True)
    assert mine[CHAT_STEER]["stored"] is None


async def test_legacy_company_can_roll_forward_and_reset_without_losing_preferences(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    await make_admin(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {"feature_defaults": "legacy", "features": {ROOM_OFFICE: False}}
    await db.commit()
    assert _steer((await client.get(ORG)).json())["allowed_above"] is False
    assert (await _put(client, ORG, True)).status_code == 422
    assert _steer((await _put(client, COMPANY, True)).json())["value"] is True
    assert _steer((await _put(client, ORG, False)).json())["blocked_by"] == "organization"
    assert _steer((await _put(client, ORG, None)).json())["value"] is True
    assert _steer((await _put(client, COMPANY, None)).json())["value"] is False
    saved = await client.patch(MINE, json={"values": {CHAT_RUNNING_ENTER: "steer"}})
    mine = {row["key"]: row for row in saved.json()["settings"]}
    assert mine[CHAT_STEER]["blocked_by"] == "company"
    assert mine[CHAT_RUNNING_ENTER]["stored"] == "steer"
    await db.refresh(tenant)
    assert tenant.settings == {"feature_defaults": "legacy", "features": {ROOM_OFFICE: False}}


async def test_legacy_goal_enrollment_only_applies_before_any_explicit_choice(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.feature_settings import CHAT_GOALS

    monkeypatch.setattr(settings, "conversation_goal_org_ids", frozenset({TEST_ORG_ID}))
    await make_admin(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {"feature_defaults": "legacy"}
    await db.commit()

    async def effective(path: str) -> bool:
        rows = (await client.get(path)).json()["settings" if path == MINE else "features"]
        return next(row["value"] for row in rows if row["key"] == CHAT_GOALS)

    assert await effective(COMPANY) is False
    assert await effective(ORG) is True
    assert await effective(MINE) is True
    assert (await _put(client, ORG, False, CHAT_GOALS)).status_code == 200
    assert await effective(MINE) is False
    assert (await _put(client, ORG, True, CHAT_GOALS)).status_code == 422
    assert (await _put(client, ORG, None, CHAT_GOALS)).status_code == 200
    assert await effective(MINE) is True
    assert (await _put(client, COMPANY, False, CHAT_GOALS)).status_code == 200
    assert await effective(MINE) is False
