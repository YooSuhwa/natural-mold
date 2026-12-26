from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.audit_actions import CONVERSATION_GATE_POLICY_UPDATE
from app.config import settings
from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_admission_policy
from app.dependencies import get_db
from app.models.organization import OrganizationRoleGrant, Tenant, TenantRoleGrant
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import conversation_gate_admin
from tests.authz.d04_support import seed_scope
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.sqlite_test_engine import TestSession

POLICY = f"{TENANT}/guardrails"
GATE = f"{POLICY}/conversation-gate"
PREFERENCES = {
    "web_mode": "enforce",
    "prohibit_original": True,
    "on_detection": "block",
    "required_detector": "kr_model",
}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI) -> AsyncIterator[None]:
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


@pytest.mark.parametrize("role", ["member", "auditor", "org_admin"])
async def test_members_read_gate_preferences_but_cannot_change_them(
    client: AsyncClient, db: AsyncSession, role: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    if role == "auditor":
        db.add(TenantRoleGrant(tenant_id=TEST_TENANT_ID, user_id=MEMBER.id, role="auditor"))
    elif role == "org_admin":
        db.add(
            OrganizationRoleGrant(
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                role="admin",
                principal_type="user",
                principal_id=MEMBER.id,
            )
        )
    await db.commit()
    read = await client.get(GATE)
    assert read.status_code == 200
    assert read.json()["configured"] == ConversationGateConfig().model_dump()
    assert read.json()["effective"] == dict.fromkeys(
        [
            "web_ingress",
            "web_output",
            "room_ingress",
            "room_output",
            "other_web",
            "slack_dm",
            "slack_channel",
            "agent_api",
        ],
        "not_applied",
    )
    denied = await client.put(GATE, json=PREFERENCES, headers={"If-Match": read.headers["etag"]})
    assert denied.status_code == 403
    assert (await client.get(GATE)).json() == read.json()


async def test_gate_keeps_shared_etag_locked_rules_and_body_free_audit(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    await make_admin(db)
    original = (await client.get(GATE)).headers["etag"]
    legacy = await client.put(
        POLICY,
        headers={"If-Match": original},
        json={
            "mode": "enforced",
            "default_template": "builtin:kr-default",
            "locked_rules": ["secrets"],
        },
    )
    assert legacy.status_code == 200
    before = await client.get(GATE)
    assert before.headers["etag"] == legacy.headers["etag"]
    stale = await client.put(GATE, json=PREFERENCES, headers={"If-Match": original})
    assert stale.status_code == 409
    marker = "synthetic-guardrail-settings@example.invalid"
    updated = await client.put(
        GATE,
        json=PREFERENCES,
        headers={
            "If-Match": before.headers["etag"],
            "User-Agent": marker,
            "X-Request-ID": marker,
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["configured"] == ConversationGateConfig.model_validate(PREFERENCES).model_dump()
    assert body["policy_version"] != before.json()["policy_version"]
    assert set(body["effective"].values()) == {"not_applied"}
    assert (await read_admission_policy(db, TEST_TENANT_ID)).mode == "off"
    assert (await client.get(GATE)).json() == body
    legacy_after = await client.get(POLICY)
    assert legacy_after.headers["etag"] == updated.headers["etag"]
    assert legacy_after.json()["locked_rules"] == ["secrets"]
    assert legacy_after.json()["mode"] == "enforced"
    [event] = [
        e for e in await actions(TEST_TENANT_ID) if e.action == CONVERSATION_GATE_POLICY_UPDATE
    ]
    assert event.tenant_id == TEST_TENANT_ID
    assert event.event_metadata == {
        "configured_mode": "enforce",
        "policy_version": body["policy_version"],
    }
    assert event.request_id and UUID(event.request_id).version == 4
    assert (
        event.user_agent
        is event.ip_address
        is event.actor_email_snapshot
        is event.target_name_snapshot
        is None
    )


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_no_original_requires_enforcement(
    db: AsyncSession, client: AsyncClient, mode: str
) -> None:
    await make_admin(db)
    original = await client.get(GATE)
    refused = await client.put(
        GATE,
        json={**PREFERENCES, "web_mode": mode},
        headers={"If-Match": original.headers["etag"]},
    )
    assert refused.status_code == 422
    assert (await client.get(GATE)).json() == original.json()


async def test_corrupt_preferences_fail_closed_and_admin_can_repair(
    db: AsyncSession,
    client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    marker = "synthetic-bad-policy@example.invalid"
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {**tenant.settings, "conversation_gate": {"web_mode": marker}}
    await make_admin(db)
    refused = await client.get(GATE)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "CONVERSATION_GATE_STALE_POLICY"
    assert marker not in refused.text and marker not in caplog.text
    etag = (await client.get(POLICY)).headers["etag"]
    repaired = await client.put(GATE, json=PREFERENCES, headers={"If-Match": etag})
    assert repaired.status_code == 200
    assert (
        repaired.json()["configured"]
        == ConversationGateConfig.model_validate(PREFERENCES).model_dump()
    )


async def test_other_company_and_missing_company_are_indistinguishable(
    db: AsyncSession, client: AsyncClient
) -> None:
    other = uuid4()
    db.add(Tenant(id=other, name="Other", slug="other", secrets_namespace=f"tenants/{other}"))
    await make_admin(db)
    read = await client.get(GATE)
    for method in ("GET", "PUT"):
        kwargs = (
            {}
            if method == "GET"
            else {"json": PREFERENCES, "headers": {"If-Match": read.headers["etag"]}}
        )
        existing = await client.request(
            method, GATE.replace(str(TEST_TENANT_ID), str(other)), **kwargs
        )
        missing = await client.request(
            method, GATE.replace(str(TEST_TENANT_ID), str(uuid4())), **kwargs
        )
        assert existing.status_code == missing.status_code == 404
        assert existing.json() == missing.json()


async def test_company_gate_settings_only_report_registered_field_names(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    response = await client.put(
        GATE, json={"web_mode": "private-value", "private-field": "private-content"}
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert {"loc": ["body", "web_mode"], "type": "invalid"} in response.json()["error"]["details"]
    assert "private" not in response.text


async def test_publication_and_operational_pause_preserve_the_read_policy(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    preferences = {**PREFERENCES, "required_detector": "common"}

    async def save() -> Response:
        read = await client.get(GATE)
        return await client.put(GATE, json=preferences, headers={"If-Match": read.headers["etag"]})

    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    draft = await save()
    assert draft.status_code == 200
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    pending = (await client.get(GATE)).json()
    assert pending["effective"]["room_ingress"] == pending["effective"]["room_output"] == "pending"
    assert pending["effective"]["web_ingress"] == pending["effective"]["web_output"] == "pending"
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    published = await save()
    assert published.status_code == 200, published.text
    active = published.json()
    assert active["effective"]["web_ingress"] == active["effective"]["web_output"] == "enforce"
    assert active["effective"]["agent_api"] == active["effective"]["other_web"] == "enforce"
    assert active["policy_version"] != pending["policy_version"]

    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    paused = (await client.get(GATE)).json()
    assert paused["effective"]["web_ingress"] == "paused"
    assert paused["effective"]["web_output"] == "enforce"
    assert paused["effective"]["room_ingress"] == paused["effective"]["room_output"] == "enforce"
    assert paused["policy_version"] == active["policy_version"]
    rejected = await save()
    assert rejected.status_code == 503
    assert rejected.json()["error"]["code"] == GateReason.ROLLOUT_PAUSED
    assert (await client.get(GATE)).json() == paused


async def test_incompatible_worker_leaves_policy_and_audit_untouched(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    original = await client.get(GATE)

    async def incompatible(_platform: object) -> None:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)

    monkeypatch.setattr(conversation_gate_admin, "require_gate_capable_workers", incompatible)
    result = await client.put(
        GATE, json=PREFERENCES, headers={"If-Match": original.headers["etag"]}
    )
    assert result.status_code == 503
    assert result.json()["error"]["code"] == GateReason.WORKER_INCOMPATIBLE
    assert (await client.get(GATE)).json() == original.json()
    assert not [
        e for e in await actions(TEST_TENANT_ID) if e.action == CONVERSATION_GATE_POLICY_UPDATE
    ]


async def test_worker_arriving_after_publication_pauses_intake_only(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    initial = await client.get(GATE)
    saved = await client.put(
        GATE,
        json={**PREFERENCES, "required_detector": "common"},
        headers={"If-Match": initial.headers["etag"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["effective"]["web_ingress"] == "enforce"

    async def incompatible(_platform: object) -> None:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)

    monkeypatch.setattr(conversation_gate_admin, "require_gate_capable_workers", incompatible)
    paused = (await client.get(GATE)).json()
    assert paused["effective"]["web_ingress"] == "paused"
    assert paused["effective"]["web_output"] == "enforce"
    assert paused["policy_version"] == saved.json()["policy_version"]


async def test_detector_outage_and_recovery_change_only_live_web_status(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)

    async def request_db() -> AsyncIterator[AsyncSession]:
        yield db

    monkeypatch.setitem(test_app.dependency_overrides, get_db, request_db)
    initial = await client.get(GATE)
    assert initial.json()["required_detector_ready"] is None
    published = await client.put(
        GATE, json=PREFERENCES, headers={"If-Match": initial.headers["etag"]}
    )
    assert published.status_code == 200, published.text
    offline = published.json()
    assert offline["required_detector_ready"] is False
    assert offline["effective"]["web_ingress"] == offline["effective"]["web_output"] == "paused"
    assert offline["effective"]["room_ingress"] == offline["effective"]["room_output"] == "paused"
    assert offline["effective"]["agent_api"] == offline["effective"]["other_web"] == "paused"

    monkeypatch.setattr(settings, "guardrail_pii_model_url", "http://pii-detector:8095")
    available = False

    async def check(version: str) -> bool:
        assert not db.in_transaction() and version != korean_detector.NOT_AVAILABLE
        return available

    monkeypatch.setattr(conversation_gate_admin, "required_detector_ready", check)
    saved = await client.put(
        GATE, json=PREFERENCES, headers={"If-Match": published.headers["etag"]}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["required_detector_ready"] is False
    assert saved.json()["effective"]["web_ingress"] == "paused"

    available = True
    recovered = (await client.get(GATE)).json()
    assert recovered["required_detector_ready"] is True
    assert (
        recovered["effective"]["web_ingress"] == recovered["effective"]["web_output"] == "enforce"
    )
    assert recovered["policy_version"] == saved.json()["policy_version"]

    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    available = False
    paused = (await client.get(GATE)).json()
    assert paused["effective"]["web_ingress"] == paused["effective"]["web_output"] == "paused"


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
async def test_default_installation_masks_until_the_company_chooses_otherwise(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    current = await client.get(GATE)
    paths = ("web_ingress", "web_output", "room_ingress", "room_output")
    assert {current.json()["effective"][path] for path in paths} == {"enforce"}
    assert (
        current.json()["configured"]
        == ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump()
    )
    for mode in ("observe", "enforce", "off"):
        current = await client.put(
            GATE,
            json={**current.json()["configured"], "web_mode": mode, "prohibit_original": False},
            headers={"If-Match": current.headers["etag"]},
        )
        assert current.status_code == 200, current.text
        body = current.json()
        assert body["configured"]["web_mode"] == mode
        assert {body["effective"][path] for path in paths} == {mode}
        assert body["effective"]["agent_api"] == body["effective"]["other_web"] == mode
        assert (await client.get(GATE)).json() == body


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
@pytest.mark.parametrize(
    ("web", "room"), [(True, True), (False, True), (True, False), (False, False)]
)
async def test_unsaved_company_respects_independent_installation_switches(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, web: bool, room: bool
) -> None:
    from app.conversation_gate.policy import current_web_ingress_policy, current_web_output_policy
    from app.conversation_gate.room_text import read_room_text_policy

    monkeypatch.setattr(settings, "conversation_gate_web_enabled", web)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", room)
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    response = await client.get(GATE)
    assert response.status_code == 200
    effective = response.json()["effective"]
    for key, enabled in (("web", web), ("room", room)):
        assert (
            effective[key + "_ingress"]
            == effective[key + "_output"]
            == ("enforce" if enabled else "not_applied")
        )
    assert (await current_web_ingress_policy(db, TEST_TENANT_ID)).mode == (
        "enforce" if web else "off"
    )
    assert (await current_web_output_policy(db, TEST_TENANT_ID) is not None) == web
    if room:
        assert (await read_room_text_policy(db, TEST_TENANT_ID)).mode == "enforce"
    else:
        with pytest.raises(GateRejected) as error:
            await read_room_text_policy(db, TEST_TENANT_ID)
        assert error.value.reason == GateReason.ROLLOUT_PAUSED


@pytest.mark.parametrize("choice", ["explicit-off", "draft", "publication-off", "corrupt"])
async def test_upgrade_does_not_replace_stored_choices(db: AsyncSession, choice: str) -> None:
    from app.conversation_gate.policy import current_web_ingress_policy, current_web_output_policy
    from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY

    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        "explicit-off": {SETTINGS_KEY: ConversationGateConfig(web_mode="off").model_dump()},
        "draft": {SETTINGS_KEY: PREFERENCES},
        "publication-off": {WEB_PUBLISHED_KEY: False},
        "corrupt": {WEB_PUBLISHED_KEY: True},
    }[choice]
    await db.commit()
    if choice == "corrupt":
        with pytest.raises(GateRejected) as failure:
            await current_web_output_policy(db, TEST_TENANT_ID)
        assert failure.value.reason == GateReason.STALE_POLICY
        return
    assert (await current_web_ingress_policy(db, TEST_TENANT_ID)).mode == "off"
    assert await current_web_output_policy(db, TEST_TENANT_ID) is None
    policy = await read_admission_policy(db, TEST_TENANT_ID)
    assert policy.configured_mode == ("enforce" if choice == "draft" else "off")


@pytest.mark.usefixtures("unconfigured_company")
async def test_web_is_installed_but_needs_publication_while_rooms_mask_by_default(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate.policy import current_web_ingress_policy, current_web_output_policy

    await make_admin(db)
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    current = await client.get(GATE)
    effective = current.json()["effective"]
    assert effective["web_ingress"] == effective["web_output"] == "not_applied"
    assert effective["room_ingress"] == effective["room_output"] == "enforce"
    assert (await current_web_ingress_policy(db, TEST_TENANT_ID)).mode == "off"
    assert await current_web_output_policy(db, TEST_TENANT_ID) is None
    applied = await client.put(
        GATE, json=current.json()["configured"], headers={"If-Match": current.headers["etag"]}
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["effective"]["web_ingress"] == "enforce"
    assert (await current_web_ingress_policy(db, TEST_TENANT_ID)).mode == "enforce"
    assert await current_web_output_policy(db, TEST_TENANT_ID) is not None
