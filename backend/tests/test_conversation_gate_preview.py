from collections.abc import AsyncIterator, Sequence
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.dependencies import get_db, verify_csrf
from app.guardrails.detectors import Finding, detect
from app.models.organization import OrganizationRoleGrant, Tenant, TenantRoleGrant
from app.services import conversation_gate_admin
from tests.authz.d04_support import seed_scope
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.sqlite_test_engine import TestSession

GATE = f"{TENANT}/guardrails/conversation-gate"
PREVIEW = f"{GATE}/preview"
REDACT = {
    "web_mode": "enforce",
    "prohibit_original": True,
    "on_detection": "redact",
    "required_detector": "common",
}


@pytest.fixture(autouse=True)
async def _scope(
    db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    await seed_scope(db)
    monkeypatch.setattr(conversation_gate_admin, "queue_sessions", lambda: TestSession)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


@pytest.mark.parametrize("role", ["member", "auditor", "org_admin"])
async def test_preview_requires_company_admin(
    client: AsyncClient, db: AsyncSession, role: str
) -> None:
    if role == "auditor":
        db.add(TenantRoleGrant(tenant_id=TEST_TENANT_ID, user_id=MEMBER.id, role="auditor"))
    elif role == "org_admin":
        db.add(
            OrganizationRoleGrant(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                role="admin",
                principal_type="user",
                principal_id=MEMBER.id,
            )
        )
    await db.commit()
    result = await client.post(PREVIEW, json=REDACT)
    assert result.status_code == 403


async def test_preview_hides_foreign_company_existence(
    db: AsyncSession, client: AsyncClient
) -> None:
    other = uuid4()
    db.add(Tenant(id=other, name="Other", slug="other", secrets_namespace=f"tenants/{other}"))
    await make_admin(db)
    foreign = await client.post(PREVIEW.replace(str(TEST_TENANT_ID), str(other)), json=REDACT)
    missing = await client.post(PREVIEW.replace(str(TEST_TENANT_ID), str(uuid4())), json=REDACT)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


async def test_preview_requires_csrf_for_admin(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.delitem(test_app.dependency_overrides, verify_csrf)
    result = await client.post(PREVIEW, json=REDACT)
    assert result.status_code == 403
    assert result.json()["error"]["code"] == "csrf_mismatch"


async def test_policy_preview_uses_live_company_settings_without_saving_changes(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    current = await client.get(GATE)
    assert current.status_code == 200
    initial = await client.post(PREVIEW, json=REDACT)
    assert initial.status_code == 200, initial.text
    sample = initial.json()["sample"]
    assert "preview@example.invalid" in sample
    for path in ("web_ingress", "web_output"):
        impact = initial.json()["paths"][path]
        assert impact["before"] == {"decision": "allowed", "text": sample}
        assert impact["after"]["decision"] == "redacted"
        assert "preview@example.invalid" not in impact["after"]["text"]
        assert impact["after"]["text"]
    for path in ("slack_dm", "slack_channel"):
        unavailable = {"decision": "not_applied", "text": None}
        assert initial.json()["paths"][path] == {"before": unavailable, "after": unavailable}

    saved = await client.put(GATE, headers={"If-Match": current.headers["etag"]}, json=REDACT)
    assert saved.status_code == 200, saved.text
    audit_before = [event.id for event in await actions(TEST_TENANT_ID)]
    response = await client.post(PREVIEW, json={**REDACT, "entity_actions": {"EMAIL": "block"}})
    assert response.status_code == 200, response.text
    for path in ("web_ingress", "web_output"):
        impact = response.json()["paths"][path]
        assert impact["before"] == initial.json()["paths"][path]["after"]
        assert impact["after"] == {"decision": "blocked", "text": None}
    unchanged = await client.get(GATE)
    assert unchanged.headers["etag"] == saved.headers["etag"]
    assert unchanged.json() == saved.json()
    assert [event.id for event in await actions(TEST_TENANT_ID)] == audit_before


async def test_preview_preserves_locked_company_rules_in_observe_mode(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    observe = {**REDACT, "web_mode": "observe", "prohibit_original": False}
    unlocked = await client.post(PREVIEW, json=observe)
    assert unlocked.status_code == 200, unlocked.text
    for path in ("web_ingress", "web_output"):
        assert unlocked.json()["paths"][path]["after"] == {
            "decision": "observed",
            "text": unlocked.json()["sample"],
        }
    original = await client.get(GATE)
    company_policy = await client.put(
        f"{TENANT}/guardrails",
        headers={"If-Match": original.headers["etag"]},
        json={
            "mode": "default",
            "default_template": "builtin:common-basic",
            "locked_rules": ["contacts"],
        },
    )
    assert company_policy.status_code == 200, company_policy.text
    response = await client.post(PREVIEW, json=observe)
    assert response.status_code == 200, response.text
    for path in ("web_ingress", "web_output"):
        decision = response.json()["paths"][path]["after"]
        assert decision["decision"] == "redacted"
        assert "preview@example.invalid" not in decision["text"]


async def test_legacy_preview_preserves_published_entity_override_and_handles_rollout_pauses(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    current = await client.get(GATE)
    saved = await client.put(
        GATE,
        headers={"If-Match": current.headers["etag"]},
        json={**REDACT, "entity_actions": {"EMAIL": "block"}, "output_hold": "complete"},
    )
    assert saved.status_code == 200, saved.text
    preview = await client.post(PREVIEW, json=REDACT)
    assert preview.status_code == 200, preview.text
    for path in ("web_ingress", "web_output"):
        change = preview.json()["paths"][path]
        assert change["before"] == change["after"] == {"decision": "blocked", "text": None}

    async def old_worker(_platform: object) -> None:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)

    monkeypatch.setattr(conversation_gate_admin, "require_gate_capable_workers", old_worker)
    for installation_enabled in (True, False):
        monkeypatch.setattr(settings, "conversation_gate_web_enabled", installation_enabled)
        paused = await client.post(PREVIEW, json=REDACT)
        assert paused.status_code == 200, paused.text
        assert paused.json()["paths"]["web_ingress"] == {
            "before": {"decision": "paused", "text": None},
            "after": {"decision": "paused", "text": None},
        }
        assert paused.json()["paths"]["web_output"] == {
            "before": {"decision": "blocked", "text": None},
            "after": {"decision": "paused", "text": None},
        }
    retained = await client.get(GATE)
    assert retained.headers["etag"] == saved.headers["etag"]
    assert retained.json()["configured"]["output_hold"] == "complete"


async def test_legacy_preview_refuses_a_retention_change_with_existing_observed_types(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    current = await client.get(GATE)
    saved = await client.put(
        GATE,
        headers={"If-Match": current.headers["etag"]},
        json={**REDACT, "prohibit_original": False, "entity_actions": {"PERSON": "observe"}},
    )
    assert saved.status_code == 200, saved.text
    retained = await client.post(PREVIEW, json=REDACT)
    assert retained.status_code == 422
    explicit = await client.post(PREVIEW, json={**REDACT, "entity_actions": {}})
    assert explicit.status_code == 200, explicit.text
    assert (await client.get(GATE)).json() == saved.json()


async def test_preview_distinguishes_unintegrated_path_and_unavailable_detector(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    inactive = await client.post(PREVIEW, json=REDACT)
    assert inactive.status_code == 200, inactive.text
    for change in inactive.json()["paths"].values():
        assert change["before"] == change["after"] == {"decision": "not_applied", "text": None}
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    unavailable = await client.post(PREVIEW, json={**REDACT, "required_detector": "kr_model"})
    assert unavailable.status_code == 200, unavailable.text
    for path in ("web_ingress", "web_output"):
        change = unavailable.json()["paths"][path]
        assert change["before"]["decision"] == "allowed"
        assert change["after"] == {"decision": "paused", "text": None}


async def test_preview_accepts_policy_fields_without_reflecting_extra_keys(
    db: AsyncSession, client: AsyncClient
) -> None:
    await make_admin(db)
    marker = "private-preview@example.invalid"
    refused = await client.post(PREVIEW, json={**REDACT, "sample": marker, marker: marker})
    assert refused.status_code == 422
    assert refused.json()["error"]["details"] == [{"loc": ["body"], "type": "invalid"}]
    assert marker not in refused.text


async def test_preview_detector_only_receives_synthetic_data_outside_the_request_transaction(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    samples: list[str] = []

    async def request_db() -> AsyncSession:
        return db

    def observe_request(text: str, packs: Sequence[str]) -> list[Finding]:
        assert not db.in_transaction()
        samples.append(text)
        return detect(text, packs)

    monkeypatch.setitem(test_app.dependency_overrides, get_db, request_db)
    monkeypatch.setattr(ingress, "detect", observe_request)
    response = await client.post(
        PREVIEW, json=REDACT, headers={"User-Agent": "private-preview-agent"}
    )
    assert response.status_code == 200, response.text
    assert set(samples) == {response.json()["sample"]}
    assert "private-preview-agent" not in samples[0]


async def test_preview_and_save_agree_when_only_room_workers_are_incompatible(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    current = await client.get(GATE)
    headers = {"If-Match": current.headers["etag"]}

    async def old_room_worker(_platform: object) -> None:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)

    monkeypatch.setattr(
        conversation_gate_admin, "require_room_control_capable_workers", old_room_worker
    )
    refused = await client.put(GATE, headers=headers, json=REDACT)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == GateReason.WORKER_INCOMPATIBLE
    preview = await client.post(PREVIEW, json=REDACT)
    assert preview.status_code == 200
    for path in ("web_ingress", "web_output"):
        change = preview.json()["paths"][path]
        assert change["before"]["decision"] == "allowed"
        assert change["after"] == {"decision": "paused", "text": None}
    assert (await client.get(GATE)).json() == current.json()

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    preview = await client.post(PREVIEW, json=REDACT)
    assert preview.json()["paths"]["web_ingress"]["after"]["decision"] == "redacted"
    saved = await client.put(GATE, headers=headers, json=REDACT)
    assert saved.status_code == 200
    assert saved.json()["effective"]["web_ingress"] == "enforce"
    assert saved.json()["effective"]["room_ingress"] == "not_applied"
