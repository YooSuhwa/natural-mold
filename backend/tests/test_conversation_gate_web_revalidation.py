"""The public send endpoint rechecks a detached inspection and reuses committed receipts."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason
from app.conversation_gate.policy import Direction, GatePolicy, read_admission_policy
from app.dependencies import get_db
from app.guardrails.policy import SETTINGS_KEY as COMPANY_GUARDRAILS_KEY
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.schemas.conversation_gate import ConversationGateConfig
from app.services.tenants.versioning import bump_timestamp
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_web_input_shapes import _endpoint, _publish_policy
from tests.test_conversation_gate_web_input_shapes import draft as draft

pytestmark = pytest.mark.usefixtures("detached_reader")


async def _assert_only_decision(
    db: AsyncSession, draft: Conversation, reason: GateReason, marker: str
) -> AuditEvent:
    assert await db.scalar(select(ConversationRunInput.id)) is None
    assert await db.scalar(select(AgUiCommandReceipt.public_run_id)) is None
    assert await db.scalar(select(ConversationRun.id)) is None
    (audit,) = (await db.scalars(select(AuditEvent))).all()
    assert audit.action == "conversation_gate.decision"
    assert audit.reason_code == reason.value
    assert audit.event_metadata is not None and set(audit.event_metadata) == {"policy_version"}
    assert audit.request_id is not None and UUID(audit.request_id).version == 4
    assert audit.reason_message is audit.user_agent is None
    assert marker not in json.dumps(audit.event_metadata)
    await db.refresh(draft)
    assert (draft.source, draft.title) == ("draft", "Before send")
    return audit


async def test_policy_publication_during_detached_scan_rejects_then_retries_same_command(
    db: AsyncSession,
    client: AsyncClient,
    draft: Conversation,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce"))
    request_sessions: list[AsyncSession] = []

    async def track_request_session() -> AsyncIterator[AsyncSession]:
        async with TestSession() as session:
            request_sessions.append(session)
            yield session

    monkeypatch.setitem(test_app.dependency_overrides, get_db, track_request_session)
    marker = "gate-race@example.invalid"
    command = ag_ui_run_input(
        draft.id,
        runId="publish-during-scan",
        messages=[{"id": "client-message", "role": "user", "content": marker}],
    )
    versions: list[str] = []
    inspect = ingress.inspect_with_observations

    async def inspect_while_publishing(
        policy: GatePolicy,
        text: str,
        *,
        identifier: bool = False,
        direction: Direction = "ingress",
        source_id: str | None = None,
        own_chat: bool = False,
    ) -> tuple[str, tuple[tuple[str, int], ...]]:
        assert request_sessions and not request_sessions[-1].in_transaction()
        safe = await inspect(
            policy,
            text,
            identifier=identifier,
            direction=direction,
            source_id=source_id,
            own_chat=own_chat,
        )
        if text == marker:
            versions.append(policy.version)
            if len(versions) == 1:
                async with TestSession() as publisher:
                    tenant = await publisher.get(Tenant, TEST_TENANT_ID)
                    assert tenant is not None
                    tenant.updated_at = bump_timestamp(tenant.updated_at)
                    await _publish_policy(
                        publisher,
                        ConversationGateConfig(web_mode="enforce", prohibit_original=True),
                    )
        assert not request_sessions[-1].in_transaction()
        return safe

    monkeypatch.setattr(ingress, "inspect_with_observations", inspect_while_publishing)
    url = _endpoint(draft.id)
    headers = {"X-Request-Id": marker, "User-Agent": marker}
    rejected = await client.post(url, json=command, headers=headers)
    assert rejected.status_code == 503, rejected.text
    assert rejected.json()["error"]["code"] == GateReason.STALE_POLICY
    assert rejected.json()["error"]["details"]["retryable"] is True
    assert marker not in rejected.text
    refusal = await _assert_only_decision(db, draft, GateReason.STALE_POLICY, marker)
    assert refusal.event_metadata == {"policy_version": versions[0]}
    current = await read_admission_policy(db, TEST_TENANT_ID)
    assert current.prohibit_original and current.version != versions[0]
    await db.commit()

    retried = await client.post(url, json=command, headers=headers)
    assert retried.status_code == 200, retried.text
    assert versions == [versions[0], current.version]
    (receipt,) = (await db.scalars(select(AgUiCommandReceipt))).all()
    assert receipt.public_run_id == command["runId"]
    assert receipt.request_digest_version.startswith("tenant-hmac-v1:")
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert queued.id == receipt.input_id and queued.admission_policy_version == current.version
    assert marker not in json.dumps(queued.input_payload)
    (sent,) = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == "conversation.message_send"))
    ).all()
    assert sent.event_metadata == {"policy_version": current.version, "decision": "redacted"}
    assert sent.actor_user_id == sent.owner_user_id == sent.target_owner_user_id == draft.user_id
    assert (sent.target_id, sent.tenant_id, sent.org_id) == (
        str(draft.id),
        draft.tenant_id,
        draft.org_id,
    )
    assert sent.request_id is not None and UUID(sent.request_id).version == 4
    assert sent.request_id != refusal.request_id
    assert all(
        value is None
        for value in (
            sent.actor_email_snapshot,
            sent.owner_email_snapshot,
            sent.actor_label,
            sent.target_name_snapshot,
            sent.user_agent,
            sent.ip_address,
            sent.reason_message,
        )
    )


@pytest.mark.parametrize("identity", ["run", "message"])
async def test_sensitive_public_identifiers_cannot_be_admitted(
    identity: str, db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    marker = "client-identity@example.invalid"
    command = ag_ui_run_input(
        draft.id,
        runId=marker if identity == "run" else "safe-run",
        messages=[
            {
                "id": marker if identity == "message" else "safe-message",
                "role": "user",
                "content": "hello",
            }
        ],
    )
    rejected = await client.post(_endpoint(draft.id), json=command)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["code"] == GateReason.POLICY_BLOCKED
    assert marker not in rejected.text
    await _assert_only_decision(db, draft, GateReason.POLICY_BLOCKED, marker)


async def test_rollout_pause_recovers_committed_binding_and_defers_new_sends(
    db: AsyncSession,
    client: AsyncClient,
    draft: Conversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    url = _endpoint(draft.id)
    command = ag_ui_run_input(draft.id, runId="ordinary-web-send")
    accepted = await client.post(url, json=command)
    assert accepted.status_code == 200, accepted.text
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert accepted.headers["X-Moldy-Message-Id"] == str(queued.id)
    assert queued.input_payload["messages"] == [
        {"id": str(queued.id), "role": "user", "content": "hi"}
    ]
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    detector = AsyncMock(side_effect=AssertionError("Paused rollout ran the detector"))
    monkeypatch.setattr(ingress, "inspect_with_observations", detector)

    duplicate = await client.post(url, json=command)
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.headers["X-Moldy-Message-Id"] == accepted.headers["X-Moldy-Message-Id"]
    changed = {**command, "messages": [{"id": "another", "role": "user", "content": "changed"}]}
    conflict = await client.post(url, json=changed)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "AG_UI_RUN_ID_CONFLICT"
    paused = await client.post(url, json={**command, "runId": "different-command"})
    assert paused.status_code == 503, paused.text
    assert paused.json()["error"]["code"] == GateReason.ROLLOUT_PAUSED
    assert (await db.scalars(select(AgUiCommandReceipt.public_run_id))).all() == [command["runId"]]
    assert len((await db.scalars(select(ConversationRunInput.id))).all()) == 1
    detector.assert_not_awaited()


async def test_command_replay_after_detector_upgrade_keeps_the_committed_input(
    db: AsyncSession, client: AsyncClient, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate import policy as gate_policy

    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    phrase = "일상을 도와드리는 비서예요"
    command = ag_ui_run_input(
        draft.id,
        runId="across-detector-upgrade",
        messages=[{"id": "ordinary-message", "role": "user", "content": phrase}],
    )
    current = await read_admission_policy(db, TEST_TENANT_ID)
    old = replace(current, detector_version="ko-pii-1.15.2+common-kr-v1")
    assert old.version != current.version
    await db.commit()
    url = _endpoint(draft.id)
    with monkeypatch.context() as previous_binary:
        previous_binary.setattr(gate_policy, "_resolve_policy", AsyncMock(return_value=old))
        first = await client.post(url, json=command)
    assert first.status_code == 200, first.text

    second = await client.post(url, json=command)
    assert second.status_code == 200, second.text
    assert second.headers["X-Moldy-Message-Id"] == first.headers["X-Moldy-Message-Id"]
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert queued.admission_policy_version == old.version
    assert queued.input_payload["messages"] == [
        {"id": str(queued.id), "role": "user", "content": "일상을 [이름]는 비서예요"}
    ]
    (receipt,) = (await db.scalars(select(AgUiCommandReceipt))).all()
    assert receipt.input_id == queued.id
    assert receipt.request_digest_version.startswith("tenant-hmac-v1:")


async def test_unpublished_web_send_accepts_existing_company_with_unreadable_guardrail_settings(
    db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {**tenant.settings, COMPANY_GUARDRAILS_KEY: {"mode": "unknown-legacy-mode"}}
    await db.commit()

    content = "unpublished@example.invalid"
    command = ag_ui_run_input(
        draft.id,
        runId="unpublished-company",
        messages=[{"id": "message", "role": "user", "content": content}],
    )
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 200, response.text
    (receipt,) = (await db.scalars(select(AgUiCommandReceipt))).all()
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert queued.id == receipt.input_id and queued.admission_inspection_status == "not_required"
    assert receipt.request_digest_version == "sha256-v1"
    assert content in json.dumps(queued.input_payload)


async def test_required_detector_replaced_after_inspection_before_acceptance(
    db: AsyncSession, client: AsyncClient, draft: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.guardrails.detectors import Finding
    from app.models.guardrail_model_setting import GuardrailModelSetting

    monkeypatch.setattr(settings, "guardrail_pii_model_url", "http://127.0.0.1:8095")
    await _publish_policy(
        db, ConversationGateConfig(web_mode="enforce", required_detector="kr_model")
    )
    content = "The model completed this scan"
    original = await read_admission_policy(db, TEST_TENANT_ID)
    await db.commit()

    async def finish_old_scan(text: str, version: str) -> list[Finding]:
        assert version == original.detector_version
        if text == content:
            async with TestSession() as operator:
                operator.add(GuardrailModelSetting(enabled=True, url="http://127.0.0.1:8096"))
                await operator.commit()
        return []

    monkeypatch.setattr(ingress, "required_findings", finish_old_scan)
    command = ag_ui_run_input(
        draft.id,
        runId="detector-replacement",
        messages=[{"id": "question", "role": "user", "content": content}],
    )
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == GateReason.STALE_POLICY
    current = await read_admission_policy(db, TEST_TENANT_ID)
    assert original.tenant_etag == current.tenant_etag
    assert original.detector_version != current.detector_version
    await _assert_only_decision(db, draft, GateReason.STALE_POLICY, content)
