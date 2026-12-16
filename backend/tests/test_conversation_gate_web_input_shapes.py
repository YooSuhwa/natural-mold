"""Ordinary web admission inspects the complete text and keeps unsupported inputs out."""

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.user import User
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY
from app.services.chat.document_inputs import document_refs, resolve_documents
from app.services.chat_resource_context_payload import frozen_resource_context_from_payload
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import (
    context_command,
    input_for_command,
    seed_context_attachment,
)

pytestmark = pytest.mark.usefixtures("detached_reader")


@pytest.fixture
async def draft(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> Conversation:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    conversation_id = await seed_conversation_with_agent(conv_title="Before send")
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    conversation.source = "draft"
    await db.commit()
    return conversation


async def _publish_policy(db: AsyncSession, policy: ConversationGateConfig) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: policy.model_dump(mode="json"),
        WEB_PUBLISHED_KEY: policy.web_mode != "off",
    }
    await db.commit()


def _endpoint(conversation_id: UUID) -> str:
    return f"/api/conversations/{conversation_id}/ag-ui/runs"


async def test_a_blocked_web_send_does_not_affect_the_next_message(
    db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    await _publish_policy(
        db,
        ConversationGateConfig(web_mode="enforce", prohibit_original=True, on_detection="block"),
    )
    conversation_id = draft.id
    url = _endpoint(conversation_id)
    blocked = "blocked-input@example.invalid"
    for run_id, content, status in (
        ("blocked-turn", blocked, 422),
        ("next-turn", "안녕", 200),
    ):
        response = await client.post(
            url,
            json=ag_ui_run_input(
                conversation_id,
                runId=run_id,
                messages=[{"id": run_id, "role": "user", "content": content}],
            ),
        )
        assert response.status_code == status, response.text
        if status == 422:
            assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"

    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert queued.conversation_id == conversation_id
    assert "안녕" in str(queued.input_payload)
    assert blocked not in str(queued.input_payload)
    (receipt,) = (await db.scalars(select(AgUiCommandReceipt))).all()
    assert receipt.input_id == queued.id and receipt.public_run_id == "next-turn"


@pytest.mark.parametrize(
    "input_kind", ["file_reference", "upload", "mixed_external_media", "external_media_only"]
)
async def test_protected_turn_accepts_authorized_files_and_rejects_external_media(
    input_kind: str,
    db: AsyncSession,
    client: AsyncClient,
    draft: Conversation,
    tmp_path: Path,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    conversation_id = draft.id
    upload = await seed_context_attachment(db, conversation_id, tmp_path)
    marker = "input-shape@example.invalid"
    if input_kind == "file_reference":
        command = context_command(conversation_id, upload.id, "file-reference")
        resource = command["forwardedProps"]["moldy"]["resourceContext"]["resources"][0]
        resource["label"] = "Report " + marker
    elif input_kind == "upload":
        upload.conversation_id = None
        upload.message_id = None
        command = ag_ui_run_input(
            conversation_id,
            runId="protected-upload",
            forwardedProps={"moldy": {"attachmentIds": [str(upload.id)]}},
        )
    else:
        content: list[dict[str, object]] = (
            [{"type": "text", "text": "keep this part"}]
            if input_kind == "mixed_external_media"
            else []
        )
        content.append(
            {"type": "image", "source": {"type": "file", "provider": "other", "value": marker}}
        )
        command = ag_ui_run_input(
            conversation_id,
            runId="external-media",
            messages=[{"id": "media", "role": "user", "content": content}],
        )
    await db.commit()
    if input_kind in ("upload", "file_reference"):
        command["messages"] = [
            {"id": "file-question", "role": "user", "content": "Review " + marker}
        ]
        response = await client.post(_endpoint(conversation_id), json=command)
        assert response.status_code == 200, response.text
        queued = await input_for_command(db, conversation_id, command["runId"])
        assert queued.admission_inspection_status == "complete"
        assert marker not in str(queued.input_payload) and "[이메일]" in str(queued.input_payload)
        if input_kind == "upload":
            assert queued.attachment_ids == [str(upload.id)]
            await db.refresh(upload)
            assert upload.conversation_id == conversation_id
        else:
            frozen = frozen_resource_context_from_payload(queued.input_payload)
            assert frozen and frozen.resources[0].id == upload.id
            assert frozen.resources[0].label == "Report [이메일]"
        return
    response = await client.post(_endpoint(conversation_id), json=command)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "CONVERSATION_GATE_UNSUPPORTED_FIELD"
    assert marker not in response.text
    assert await db.scalar(select(ConversationRunInput.id)) is None
    assert await db.scalar(select(ConversationRun.id)) is None
    assert await db.scalar(select(AgUiCommandReceipt.public_run_id)) is None
    assert (
        await db.scalar(
            select(AuditEvent.id).where(AuditEvent.action == "conversation.message_send")
        )
        is None
    )
    await db.refresh(draft)
    assert (draft.source, draft.title) == ("draft", "Before send")
    await db.refresh(upload)
    assert upload.conversation_id == conversation_id


async def test_disabled_company_retains_authorized_resource_snapshots(
    db: AsyncSession,
    client: AsyncClient,
    draft: Conversation,
    tmp_path: Path,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    attachment = await seed_context_attachment(db, draft.id, tmp_path)
    command = context_command(draft.id, attachment.id, "off-resource")
    await db.commit()
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 200, response.text
    queued = await input_for_command(db, draft.id, command["runId"])
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    assert frozen is not None
    assert len(frozen.resources) == 1
    item = frozen.resources[0]
    assert item.document and item.id == attachment.id and item.text == ""
    assert item.content_sha256 == hashlib.sha256(b"enqueue snapshot").hexdigest()
    assert "enqueue snapshot" not in str(queued.input_payload)
    files = await resolve_documents(db, unit_context(TEST_USER_ID), document_refs(frozen, False))
    assert await run_in_threadpool(files[str(attachment.id)].path.read_bytes) == b"enqueue snapshot"


async def test_foreign_and_missing_uploads_have_the_same_response_under_enforcement(
    db: AsyncSession, client: AsyncClient, draft: Conversation, tmp_path: Path
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    upload = await seed_context_attachment(db, draft.id, tmp_path)
    owner = User(id=uuid4(), email="other-owner@example.invalid", name="Other")
    db.add(owner)
    await db.flush()
    upload.user_id = owner.id
    upload.conversation_id = upload.message_id = None
    await db.commit()

    errors = []
    for attachment_id in (upload.id, uuid4()):
        command = ag_ui_run_input(
            draft.id,
            runId="upload-permission",
            forwardedProps={"moldy": {"attachmentIds": [str(attachment_id)]}},
        )
        response = await client.post(_endpoint(draft.id), json=command)
        assert response.status_code == 404, response.text
        errors.append(response.json()["error"])
    assert errors[0] == errors[1]
    assert errors[0]["code"] == "FILE_NOT_FOUND"
    assert await db.scalar(select(ConversationRunInput.id)) is None
    assert await db.scalar(select(AgUiCommandReceipt.public_run_id)) is None
    await db.refresh(upload)
    assert upload.conversation_id is upload.message_id is None


async def test_disabled_company_retains_external_media_omission(
    db: AsyncSession, client: AsyncClient, draft: Conversation
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    marker = "off-media@example.invalid"
    content = [
        {"type": "image", "source": {"type": "url", "value": f"https://example.invalid/{marker}"}}
    ]
    command = ag_ui_run_input(
        draft.id,
        runId="disabled-media",
        messages=[{"role": "user", "id": "media", "content": content}],
    )
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 200, response.text
    queued = await input_for_command(db, draft.id, command["runId"])
    messages = queued.input_payload["messages"]
    assert isinstance(messages, list) and len(messages) == 1 and isinstance(messages[0], dict)
    assert messages[0]["content"] == ""
    assert messages[0]["additional_kwargs"] == {OMITTED_MEDIA_KEY: True}
    assert marker not in json.dumps(queued.input_payload)


async def test_split_text_parts_are_inspected_as_one_normalized_message(
    db: AsyncSession,
    client: AsyncClient,
    draft: Conversation,
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    marker = "input-shape@example.invalid"
    content = [
        {"type": "text", "text": "Contact input-shape@"},
        {"type": "text", "text": "example.invalid please"},
    ]
    command = ag_ui_run_input(
        draft.id,
        runId="split-parts",
        messages=[{"role": "user", "id": "parts", "content": content}],
    )
    response = await client.post(_endpoint(draft.id), json=command)
    assert response.status_code == 200, response.text
    queued = await input_for_command(db, draft.id, command["runId"])
    assert queued.admission_inspection_status == "complete"
    assert marker not in json.dumps(queued.input_payload)
    messages = queued.input_payload["messages"]
    assert isinstance(messages, list) and len(messages) == 1
    assert isinstance(messages[0], dict) and isinstance(messages[0]["content"], str)
    assert messages[0]["content"].startswith("Contact ") and messages[0]["content"].endswith(
        " please"
    )
    await db.refresh(draft)
    assert draft.title == messages[0]["content"]


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
@pytest.mark.parametrize("ticket", [False, True])
async def test_default_send_masks_before_storage_without_saving_a_policy(
    db: AsyncSession, client: AsyncClient, draft: Conversation, ticket: bool
) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    assert SETTINGS_KEY not in tenant.settings and WEB_PUBLISHED_KEY not in tenant.settings
    original = dict(tenant.settings)
    email, phone = "gate-default@example.com", "010-1234-5678"
    result = await client.post(
        _endpoint(draft.id),
        headers={"X-Moldy-Private-Inputs": "1"} if ticket else {},
        json=ag_ui_run_input(
            draft.id,
            runId="default-send",
            messages=[{"id": "m1", "role": "user", "content": f"연락처 {email} {phone}"}],
        ),
    )
    assert result.status_code == 200, result.text
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    assert queued.admission_inspection_status == "complete"
    assert "연락처" in str(queued.input_payload)
    assert email not in str(queued.input_payload) and phone not in str(queued.input_payload)
    (receipt,) = (await db.scalars(select(AgUiCommandReceipt))).all()
    assert receipt.input_id == queued.id
    assert receipt.request_digest_version.startswith("tenant-hmac-v1:")
    token = result.headers.get("X-Moldy-Private-Inputs")
    if ticket:
        assert token and email not in token and phone not in token
        assert token not in repr((queued.__dict__, receipt.__dict__, result.text))
        assert "[이메일]#1" in str(queued.input_payload) and "[전화번호]#2" in str(
            queued.input_payload
        )
        assert result.headers["cache-control"] == "no-store"
    else:
        assert not token
    await db.refresh(tenant)
    assert tenant.settings == original
