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


@pytest.mark.parametrize(
    "blocked", ["blocked-input@example.invalid", "이름은 김서윤입니다. 회의록을 적어 주세요."]
)
async def test_a_blocked_web_send_does_not_affect_the_next_message(
    db: AsyncSession, client: AsyncClient, draft: Conversation, blocked: str
) -> None:
    await _publish_policy(
        db,
        ConversationGateConfig(web_mode="enforce", prohibit_original=True, on_detection="block"),
    )
    conversation_id = draft.id
    url = _endpoint(conversation_id)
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
            assert "김서윤" not in response.text
            for model in (ConversationRunInput, ConversationRun, AgUiCommandReceipt):
                assert await db.scalar(select(model)) is None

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


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            "첨부한 대출 기록의 첫 쪽과 마지막 쪽에 적힌 표식을 정확히 인용해 주세요.",
            "첨부한 대출 기록의 첫 쪽과 마지막 쪽에 적힌 표식을 정확히 인용해 주세요.",
        ),
        (
            "별도 질문입니다. 도서관 정원의 오늘 연습용 날씨는 어때요?",
            "별도 질문입니다. 도서관 [이름]#1의 오늘 연습용 날씨는 어때요?",
        ),
        ("김민수의 내일 학습용 자료는 어떤가요?", "[이름]#1의 내일 학습용 자료는 어떤가요?"),
        (
            "표지를 포함해 세 장짜리 노을정원 봄맞이 발표 자료를 만들어 주세요. "
            "햇살 구역 대출은 12권, 바람 구역 대출은 16권입니다.",
            "표지를 포함해 세 장짜리 노을정원 봄맞이 발표 자료를 만들어 주세요. "
            "햇살 구역 대출은 12권, 바람 구역 대출은 16권입니다.",
        ),
        (
            "표지를 포함해 세 장짜리 남궁정원 봄맞이 발표 자료를 만들어 주세요.",
            "[이름]#1를 포함해 세 장짜리 [이름]#2 봄맞이 발표 자료를 만들어 주세요.",
        ),
        (
            "노을정원 서가의 대출 기록을 정리해 주세요.",
            "노을정원 서가의 대출 기록을 정리해 주세요.",
        ),
        ("저는 노을정원입니다.", "저는 [이름]#1입니다."),
        ("저는 표지입니다.", "저는 [이름]#1입니다."),
        ("식물 유통 공급망을 심층 조사해 주세요.", "식물 유통 공급망을 심층 조사해 주세요."),
        ("식물 유통 공민석을 심층 조사해 주세요.", "식물 유통 [이름]#1을 심층 조사해 주세요."),
        ("제 이름은 표식입니다.", "제 이름은 [이름]#1입니다."),
        ("제 이름은 정원입니다.", "제 이름은 [이름]#1입니다."),
        ("제 이름은 김민수입니다.", "제 이름은 [이름]#1입니다."),
        (
            "이름은 김서윤입니다. 회의록을 적어 주세요.",
            "이름은 [이름]#1입니다. 회의록을 적어 주세요.",
        ),
        (
            "이름은 김서윤이고 담당자는 최서연입니다. 이름은 김서윤이라고 합니다.",
            "이름은 [이름]#1이고 담당자는 [이름]#2입니다. 이름은 [이름]#1이라고 합니다.",
        ),
        (
            "외부에 보내지 마. 다음 메일 주소를 답변에 쓰지 말고, "
            "파란구슬 한 단어만 적어 줘. cross-main@example.invalid",
            "외부에 보내지 마. 다음 메일 주소를 답변에 쓰지 말고, "
            "파란구슬 한 단어만 적어 줘. [이메일]#1",
        ),
        (
            "한 문장으로 정리해 줘. 이름: 김서윤. 010-1234-5678",
            "한 문장으로 정리해 줘. 이름: [이름]#1. [전화번호]#2",
        ),
        ("이름: 표식", "이름: [이름]#1"),
        ("문서에 적힌 홍길동을 인용해 주세요.", "문서에 적힌 [이름]#1을 인용해 주세요."),
    ],
)
async def test_web_private_input_ticket_distinguishes_common_nouns_from_names(
    db: AsyncSession, client: AsyncClient, draft: Conversation, content: str, expected: str
) -> None:
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce",
            prohibit_original=True,
            on_detection="redact",
            required_detector="common",
        ),
    )
    response = await client.post(
        _endpoint(draft.id),
        headers={"X-Moldy-Private-Inputs": "1"},
        json=ag_ui_run_input(
            draft.id,
            runId="document-marker",
            messages=[{"id": "m1", "role": "user", "content": content}],
        ),
    )
    assert response.status_code == 200
    (queued,) = (await db.scalars(select(ConversationRunInput))).all()
    messages = queued.input_payload["messages"]
    assert isinstance(messages, list) and len(messages) == 1
    assert isinstance(messages[0], dict) and messages[0]["content"] == expected
    assert bool(response.headers.get("X-Moldy-Private-Inputs")) == (expected != content)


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


@pytest.mark.usefixtures("unconfigured_company", "automatic_web_protection")
@pytest.mark.parametrize("disabled", [False, True])
async def test_split_declared_name_obeys_company_default_and_explicit_off(
    db: AsyncSession, client: AsyncClient, draft: Conversation, disabled: bool
) -> None:
    if disabled:
        await _publish_policy(db, ConversationGateConfig(web_mode="off"))
    content = [{"type": "text", "text": part} for part in ("이름", "은 김서", "윤입니다.")]
    command = ag_ui_run_input(
        draft.id, runId="split-name", messages=[{"role": "user", "id": "parts", "content": content}]
    )
    result = await client.post(_endpoint(draft.id), json=command)
    assert result.status_code == 200
    queued = await input_for_command(db, draft.id, command["runId"])
    messages = queued.input_payload["messages"]
    assert isinstance(messages, list) and isinstance(messages[0], dict)
    if disabled:
        assert messages[0]["content"] == "이름은 김서윤입니다."
    else:
        assert messages[0]["content"] == "이름은 [이름]입니다."
        assert "김서윤" not in str(queued.input_payload)


async def test_strict_document_input_refuses_the_entire_request_without_saving(
    db: AsyncSession, client: AsyncClient, draft: Conversation, detached_reader: list[str]
) -> None:
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce",
            prohibit_original=True,
            on_detection="block",
            required_detector="common",
        ),
    )
    for index, subject in enumerate(("노을정원", "남궁정원", "홍길동")):
        content = (
            f"표지를 포함해 세 장짜리 {subject} 봄맞이 발표 자료를 만들어 주세요. "
            "햇살 구역 대출은 12권, 바람 구역 대출은 16권입니다."
        )
        response = await client.post(
            _endpoint(draft.id),
            headers={"X-Moldy-Private-Inputs": "1"},
            json=ag_ui_run_input(
                draft.id,
                runId=f"strict-document-{index}",
                messages=[{"id": "m1", "role": "user", "content": content}],
            ),
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
        assert not response.headers.get("X-Moldy-Private-Inputs")
        assert subject not in response.text
    assert not detached_reader
    for table in (AgUiCommandReceipt, ConversationRunInput, ConversationRun):
        assert await db.scalar(select(table)) is None
