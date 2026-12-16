"""An instruction for the working run carries attachments and references (C2-c).

They are handled as a run's own input is: checked when the instruction is accepted,
prepared again when the run takes it, and carried unchanged to the next run when the
run that was sent them ends first.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from anyio import Path as AsyncPath
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import (
    ATTACHMENT_REFS_KEY,
    AttachmentFile,
    AttachmentInputMiddleware,
    AttachmentInputs,
)
from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.model_input_receipt import delivered_text, text_digest
from app.config import settings
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
from app.schemas.conversation_run_steer import ConversationRunSteerResponse
from app.services import conversation_run_queue_service, conversation_run_service
from app.services.chat_resource_context import ChatResourceContextResolver
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_run_queue_promotion import apply_pending_input
from app.services.conversation_run_steer_rollover import queue_at_end
from app.services.conversation_run_steers import (
    admit_steer,
    claim_steers_for_model,
    get_conversation_steer_watermarks,
    stage_steer_extras,
)
from app.services.steer_inputs import REFERENCES_WITHDRAWN, rollover_payload
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_conversation_run_steers_service import OWNER, _running
from tests.test_conversation_run_steers_service import enable_steering as enable_steering


@pytest.fixture(autouse=True)
def attachments_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", True)


async def _upload(
    db: AsyncSession,
    tmp_path: Path,
    *,
    name: str = "notes.txt",
    mime: str = "text/plain",
    body: bytes = b"hello from the upload",
    conversation_id: uuid.UUID | None = None,
    user_id: uuid.UUID = TEST_USER_ID,
) -> MessageAttachment:
    path = tmp_path / f"{uuid.uuid4()}-{name}"
    path.write_bytes(body)
    row = MessageAttachment(
        user_id=user_id,
        conversation_id=conversation_id,
        filename=name,
        mime_type=mime,
        size_bytes=len(body),
        storage_path=str(path),
        url=f"/api/uploads/{name}",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(row)
    await db.commit()
    return row


async def _send(db: AsyncSession, run: Any, text: str = "이 파일도 봐 줘", **extra: Any):
    row = await admit_steer(
        db,
        conversation_id=run.conversation_id,
        run_id=run.id,
        context=OWNER,
        client_request_id=extra.pop("request_id", uuid.uuid4()),
        text=text,
        **extra,
    )
    await db.commit()
    return row


async def _vision(db: AsyncSession, run: Any, supports: bool | None) -> str:
    agent = await db.get(Agent, run.agent_id)
    assert agent is not None and agent.model_id is not None
    model = await db.get(Model, agent.model_id)
    assert model is not None
    model.supports_vision = supports
    await db.commit()
    return str(model.id)


@pytest.mark.parametrize("mode", ["applied", "disabled", "withdrawn", "foreign_upload"])
async def test_apply_queued_instruction_preserves_and_rechecks_its_extras(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    run = await _running(db)
    assert run.agent_id is not None
    upload = await _upload(db, tmp_path, conversation_id=run.conversation_id)
    source = await _upload(db, tmp_path, conversation_id=run.conversation_id)
    resource = ChatResourceContextRequest(
        resources=[ChatResourceReference(kind="file", id=source.id)]
    )
    frozen = await ChatResourceContextResolver(
        db, ResourceContextScope(OWNER, run.agent_id, run.conversation_id)
    ).resolve(resource)
    input_payload = rollover_payload("Use the attached material.", frozen.model_dump(mode="json"))
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=run.conversation_id,
        context=OWNER,
        client_request_id=str(uuid.uuid4()),
        source="chat",
        input_payload=input_payload,
        attachment_ids=[upload.id],
        checkpoint_id=None,
        priority=0,
    )
    admission: dict[str, JsonValue] = {"root_model_id": "pinned-at-queue-time", "images": {}}
    queued.image_description_admission = admission
    if mode == "disabled":
        monkeypatch.setattr(settings, "chat_steer_attachments_enabled", False)
    elif mode == "withdrawn":
        await db.delete(source)
    elif mode == "foreign_upload":
        upload.user_id = uuid.uuid4()
    await db.commit()
    arguments = {
        "conversation_id": run.conversation_id,
        "input_id": queued.id,
        "context": OWNER,
        "expected_revision": queued.revision,
        "run_id": run.id,
    }
    if mode != "applied":
        expected = 409 if mode == "disabled" else 404
        with pytest.raises((HTTPException, AppError)) as refused:
            await apply_pending_input(db, **arguments)
        error = refused.value
        assert (error.status_code if isinstance(error, HTTPException) else error.status) == expected
        if mode == "disabled":
            assert isinstance(error, HTTPException)
            assert isinstance(error.detail, dict)
            assert error.detail.get("code") == "STEER_ATTACHMENTS_DISABLED"
        assert queued.status == "pending"
        assert await db.scalar(select(ConversationRunSteer)) is None
        return

    assert (await apply_pending_input(db, **arguments)).status == "canceled"
    await db.commit()
    assert (await apply_pending_input(db, **arguments)).id == queued.id
    [receipt] = (await db.scalars(select(ConversationRunSteer))).all()
    assert receipt.run_id == run.id
    assert receipt.attachment_ids == [str(upload.id)]
    assert receipt.image_description_admission == admission
    assert rollover_payload(receipt.text, receipt.resource_context) == queued.input_payload
    assert run.cancel_requested_at is None


async def test_attachments_wait_for_the_installation_to_allow_them(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", False)
    run = await _running(db)
    upload = await _upload(db, tmp_path)
    upload_id = upload.id

    with pytest.raises(HTTPException) as refused:
        await _send(db, run, attachment_ids=[upload.id])
    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "STEER_ATTACHMENTS_DISABLED"  # type: ignore[index]
    await db.rollback()
    await db.refresh(run)
    assert (await _send(db, run, "텍스트만")).attachment_ids == []
    linked = await db.scalar(
        select(MessageAttachment.conversation_id).where(MessageAttachment.id == upload_id)
    )
    assert linked is None


@pytest.mark.parametrize("rollover", [False, True])
async def test_expiry_spares_accepted_uploads_until_delivery(
    db: AsyncSession, tmp_path: Path, rollover: bool
) -> None:
    from app.services.chat.attachments import gc_orphan_attachments

    run = await _running(db)
    pending = await _upload(db, tmp_path)
    abandoned = await _upload(db, tmp_path)
    pending.created_at = abandoned.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        hours=48
    )
    await db.commit()
    expired_id = abandoned.id
    row = await _send(db, run, attachment_ids=[pending.id])
    if rollover:
        await conversation_run_service.transition_run(db, run, "completed")
        await db.commit()
        await queue_at_end(db, row, OWNER)
        assert row.status == "queued"

    assert await gc_orphan_attachments(db, retention_hours=24) == 1
    await db.refresh(pending)
    assert await AsyncPath(pending.storage_path).is_file()
    assert await db.get(MessageAttachment, expired_id) is None
    if not rollover:
        with pytest.raises(AppError) as expired:
            await _send(db, run, attachment_ids=[expired_id])
        assert expired.value.status == 404


async def test_an_upload_is_checked_and_linked_when_the_instruction_is_accepted(
    db: AsyncSession, tmp_path: Path
) -> None:
    run = await _running(db)
    mine = await _upload(db, tmp_path)
    someone_elses = await _upload(db, tmp_path, user_id=uuid.uuid4())

    with pytest.raises(AppError) as hidden:
        await _send(db, run, attachment_ids=[someone_elses.id])
    assert hidden.value.status == 404
    await db.rollback()
    await db.refresh(run)
    await db.refresh(mine)

    request_id = uuid.uuid4()
    row = await _send(db, run, attachment_ids=[mine.id, mine.id], request_id=request_id)

    assert row.attachment_ids == [str(mine.id)]
    await db.refresh(mine)
    assert mine.conversation_id == run.conversation_id
    receipt = ConversationRunSteerResponse.model_validate(row)
    assert receipt.attachment_ids == [mine.id] and receipt.resources == []
    assert (await _send(db, run, attachment_ids=[mine.id], request_id=request_id)).id == row.id
    with pytest.raises(HTTPException) as conflict:
        await _send(db, run, attachment_ids=[], request_id=request_id)
    assert conflict.value.detail["code"] == "STEER_IDEMPOTENCY_CONFLICT"  # type: ignore[index]


@pytest.mark.parametrize(
    ("vision", "mime", "form"),
    [
        (True, "image/png", "image"),
        (False, "image/png", "image_no_vision"),
        (None, "image/png", "image_no_vision"),
        (True, "text/plain", "text"),
        (True, "application/pdf", "pdf"),
        (True, "application/zip", "unsupported"),
    ],
)
async def test_the_run_takes_the_attachments_in_the_form_its_model_reads(
    db: AsyncSession, tmp_path: Path, vision: bool | None, mime: str, form: str
) -> None:
    run = await _running(db)
    model_id = await _vision(db, run, vision)
    upload = await _upload(db, tmp_path, name="file.bin", mime=mime)
    row = await _send(db, run, attachment_ids=[upload.id])

    [claimed] = await claim_steers_for_model(db, conversation_id=run.conversation_id, run_id=run.id)
    message_id = steer_message_id(claimed.id)
    staged = await stage_steer_extras(
        db,
        [claimed],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=model_id,
        message_ids={claimed.id: message_id},
    )
    await db.commit()

    assert claimed.id == row.id
    [ref] = staged[row.id].refs
    assert (ref["id"], ref["form"], ref["filename"]) == (str(upload.id), form, "file.bin")
    assert staged[row.id].context_text is None
    await db.refresh(upload)
    assert upload.message_id == message_id
    await db.refresh(run)
    assert ref in (run.metadata_json or {})["attachment_inputs"]["items"]


async def test_a_text_instruction_costs_no_extra_preparation(db: AsyncSession) -> None:
    run = await _running(db)
    await _send(db, run, "그냥 텍스트")
    [claimed] = await claim_steers_for_model(db, conversation_id=run.conversation_id, run_id=run.id)

    staged = await stage_steer_extras(
        db,
        [claimed],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=None,
        message_ids={claimed.id: steer_message_id(claimed.id)},
    )

    assert staged == {}


async def test_references_are_frozen_then_authorized_again_when_the_run_takes_them(
    db: AsyncSession, tmp_path: Path
) -> None:
    run = await _running(db)
    source = await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"reference")
    resources = ChatResourceContextRequest(
        resources=[ChatResourceReference(kind="file", id=source.id)]
    )
    row = await _send(db, run, "이 자료 기준으로", resources=resources)

    assert row.resource_context is not None
    assert row.resource_context["resources"][0]["text"] == ""
    assert row.resource_context["resources"][0]["document"]
    receipt = ConversationRunSteerResponse.model_validate(row)
    assert receipt.resources == [{"kind": "file", "id": str(source.id)}]

    [claimed] = await claim_steers_for_model(db, conversation_id=run.conversation_id, run_id=run.id)
    staged = await stage_steer_extras(
        db,
        [claimed],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=None,
        message_ids={claimed.id: steer_message_id(claimed.id)},
    )
    assert staged[row.id].context_text is None
    [ref] = staged[row.id].refs
    assert ref["id"] == str(source.id)
    assert ref["content_sha256"] == row.resource_context["resources"][0]["content_sha256"]

    await db.commit()
    later = await _send(db, run, "다음 지시", resources=resources)
    await db.delete(source)
    await db.commit()
    [taken] = await claim_steers_for_model(
        db, conversation_id=run.conversation_id, run_id=run.id, checkpointed_ids=[row.id]
    )
    withdrawn = await stage_steer_extras(
        db,
        [taken],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=None,
        message_ids={taken.id: steer_message_id(taken.id)},
    )
    assert taken.id == later.id
    assert withdrawn[later.id].context_text == REFERENCES_WITHDRAWN


async def test_a_reference_the_sender_may_not_read_is_refused_at_once(
    db: AsyncSession, tmp_path: Path
) -> None:
    run = await _running(db)
    foreign = await _upload(db, tmp_path, user_id=uuid.uuid4())

    with pytest.raises(HTTPException) as refused:
        await _send(
            db,
            run,
            resources=ChatResourceContextRequest(
                resources=[ChatResourceReference(kind="file", id=foreign.id)]
            ),
        )

    assert refused.value.status_code == 404


async def test_an_image_description_is_allowed_for_the_instruction_as_for_a_run_input(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import steer_inputs
    from app.services.chat.image_description_admission import ADMISSION_KEY

    run = await _running(db)
    model_id = await _vision(db, run, False)
    upload = await _upload(db, tmp_path, name="chart.png", mime="image/png")
    admission = {
        "root_model_id": model_id,
        "images": {str(upload.id): {"model_id": str(uuid.uuid4()), "content_sha256": "0" * 64}},
    }
    monkeypatch.setattr(steer_inputs, "capture_admission", AsyncMock(return_value=admission))
    pinned = AsyncMock()
    monkeypatch.setattr(steer_inputs, "pin_description", pinned)
    row = await _send(db, run, "이 그래프 설명해 줘", attachment_ids=[upload.id])
    assert row.image_description_admission == admission

    [claimed] = await claim_steers_for_model(db, conversation_id=run.conversation_id, run_id=run.id)
    await stage_steer_extras(
        db,
        [claimed],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=model_id,
        message_ids={claimed.id: steer_message_id(claimed.id)},
    )
    await db.commit()

    await db.refresh(run)
    assert (run.metadata_json or {})[ADMISSION_KEY]["images"] == admission["images"]
    [call] = pinned.await_args_list
    assert call.kwargs["question"] == "이 그래프 설명해 줘"
    assert call.kwargs["run_id"] == run.id and call.kwargs["root_model_id"] == model_id


async def test_an_instruction_the_run_did_not_take_starts_the_next_run_with_its_files(
    db: AsyncSession, tmp_path: Path
) -> None:
    run = await _running(db)
    upload = await _upload(db, tmp_path)
    source = await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"reference")
    resources = ChatResourceContextRequest(
        resources=[ChatResourceReference(kind="file", id=source.id)]
    )
    row = await _send(db, run, "다음 턴에서", attachment_ids=[upload.id], resources=resources)
    row.image_description_admission = {"root_model_id": "m", "images": {}}
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()

    await queue_at_end(db, row, OWNER)
    await db.commit()

    queued = await db.get(ConversationRunInput, row.queued_input_id)
    assert queued is not None and row.status == "queued"
    assert queued.attachment_ids == [str(upload.id)]
    assert queued.image_description_admission == {"root_model_id": "m", "images": {}}
    assert queued.input_payload == rollover_payload(row.text, row.resource_context)
    # The goal follows what the user sent: it settles once the next run did it. (A
    # rollover proves its branch from the checkpoint before it starts; this run has none,
    # so it is started as the ordinary input the goal check reads.)
    queued.source = "chat"
    await db.commit()
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=run.conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == queued.id
    await conversation_run_service.transition_run(db, claimed.run, "running")
    await conversation_run_service.transition_run(db, claimed.run, "completed")
    await db.commit()
    marks = await get_conversation_steer_watermarks(db, run.conversation_id)
    assert not marks.has_unresolved


async def test_an_edited_rollover_does_not_settle_the_instruction(
    db: AsyncSession, tmp_path: Path
) -> None:
    run = await _running(db)
    upload = await _upload(db, tmp_path)
    row = await _send(db, run, "파일과 함께", attachment_ids=[upload.id])
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()
    await queue_at_end(db, row, OWNER)
    queued = await db.get(ConversationRunInput, row.queued_input_id)
    assert queued is not None
    queued.attachment_ids = []
    queued.source = "chat"
    await db.commit()

    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=run.conversation_id, context=OWNER
    )
    assert claimed is not None
    await conversation_run_service.transition_run(db, claimed.run, "running")
    await conversation_run_service.transition_run(db, claimed.run, "completed")
    await db.commit()

    assert (await get_conversation_steer_watermarks(db, run.conversation_id)).has_unresolved


def test_a_delivered_instruction_is_recognized_with_its_attachments_expanded() -> None:
    text = "이 파일도 봐 줘"
    expanded = [
        {"type": "text", "text": text},
        {"type": "text", "text": "[첨부 파일: notes.txt]\nhello"},
    ]

    assert delivered_text(text) == text
    assert delivered_text(expanded) == text
    assert text_digest(delivered_text(expanded) or "") == text_digest(text)
    assert delivered_text([{"type": "image", "base64": "x"}]) is None
    assert delivered_text([]) is None


async def test_the_attachment_middleware_reads_an_upload_linked_after_the_run_started(
    tmp_path: Path,
) -> None:
    path = tmp_path / "late.txt"
    path.write_text("added while working", encoding="utf-8")
    late = AttachmentFile(id="late", filename="late.txt", mime_type="text/plain", path=path)
    asked: list[set[str]] = []

    async def load(ids: Any) -> dict[str, AttachmentFile]:
        asked.append(set(ids))
        return {"late": late} if "late" in ids else {}

    middleware = AttachmentInputMiddleware(AttachmentInputs({}, True, None, load=load))
    message = HumanMessage(
        content="이것도",
        id="steer",
        additional_kwargs={
            ATTACHMENT_REFS_KEY: [
                {"id": "late", "filename": "late.txt", "mime_type": "text/plain", "form": "text"},
                {"id": "gone", "filename": "x.txt", "mime_type": "text/plain", "form": "text"},
            ]
        },
    )
    seen: list[Any] = []

    async def handler(request: Any) -> AIMessage:
        seen.append(request.messages)
        return AIMessage(content="ok")

    class _Request:
        def __init__(self, messages: list[Any]) -> None:
            self.messages = messages

        def override(self, **changes: Any) -> _Request:
            return _Request(changes["messages"])

    for _ in range(2):
        await middleware.awrap_model_call(_Request([message]), handler)  # type: ignore[arg-type]

    blocks = seen[0][0].content
    assert blocks[0] == {"type": "text", "text": "이것도"}
    assert "added while working" in str(blocks[1])
    assert "찾을 수 없어" in str(blocks[2])
    assert asked == [{"late", "gone"}, {"late", "gone"}]


async def test_a_run_without_uploads_still_reads_an_instruction_with_attachments(
    db: AsyncSession, tmp_path: Path
) -> None:
    from app.services.chat.attachment_inputs import prepare_attachment_inputs

    run = await _running(db)
    model_id = await _vision(db, run, True)
    conversation = await db.get(Conversation, run.conversation_id)
    assert conversation is not None

    _payload, inputs = await prepare_attachment_inputs(
        db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=unit_context(TEST_USER_ID),
        model_id=model_id,
        attachment_ids=None,
        input_payload={"messages": []},
        tag_input=False,
    )

    assert inputs is not None and inputs.files == {} and inputs.supports_vision is True
    upload = await _upload(db, tmp_path, conversation_id=run.conversation_id)
    assert inputs.load is not None
    found = await inputs.load([str(upload.id), str(uuid.uuid4())])
    assert list(found) == [str(upload.id)]


async def test_a_switched_off_worker_still_reads_files_an_earlier_claim_staged(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run recovered after the switch was turned off may find an instruction with files
    in its checkpoint, staged while the switch was on. Its files are read, not reported
    missing: the switch stops new claims, not what an earlier claim already gave the run."""
    from app.services.chat.attachment_inputs import prepare_attachment_inputs

    run = await _running(db)
    model_id = await _vision(db, run, True)
    await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"earlier file")
    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", False)

    _payload, inputs = await prepare_attachment_inputs(
        db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=OWNER,
        model_id=model_id,
        attachment_ids=None,
        input_payload={"messages": []},
        tag_input=False,
    )

    late = await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"staged file")
    assert inputs is not None and inputs.load is not None
    assert list(await inputs.load([str(late.id)])) == [str(late.id)]


async def test_a_run_without_uploads_adds_nothing_while_instructions_are_text_only(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.chat.attachment_inputs import prepare_attachment_inputs

    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", False)
    run = await _running(db)

    _payload, inputs = await prepare_attachment_inputs(
        db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=OWNER,
        model_id=None,
        attachment_ids=None,
        input_payload={"messages": []},
        tag_input=False,
    )

    assert inputs is None
    rows = await db.scalars(select(MessageAttachment))
    assert list(rows) == []


@pytest.mark.parametrize(
    "change", [None, "drop_attachment", "rewrite_attachment", "drop_reference", "rewrite_image"]
)
async def test_a_working_run_confirms_only_the_input_seen_by_the_model(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str | None
) -> None:
    """The whole path: accepted mid-run, staged before the next model call, expanded by the
    attachment middleware for that call, and confirmed as delivered."""
    import asyncio

    from deepagents import create_deep_agent
    from langchain.agents.middleware import AgentMiddleware, ModelRequest
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import BaseMessage
    from langchain_core.runnables import RunnableConfig
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime import chat_steer_middleware as steer
    from app.agent_runtime.chat_steer_checkpoint import confirmed_steer_ids
    from app.services.chat.attachment_inputs import prepare_attachment_inputs
    from app.services.conversation_run_steers import CONVERSATION_STEERS
    from app.tenancy.checkpoint_audit import run_configurable
    from tests.sqlite_test_engine import TestSession
    from tests.test_attachment_inputs import _png

    monkeypatch.setattr("app.services.document_jobs.tenant_sessions", lambda _: TestSession)
    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    run = await _running(db)
    model_id = await _vision(db, run, True)
    _payload, inputs = await prepare_attachment_inputs(
        db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=OWNER,
        model_id=model_id,
        attachment_ids=None,
        input_payload={"messages": []},
        tag_input=False,
    )
    assert inputs is not None
    upload = await _upload(db, tmp_path, body=b"the supplier list from the file")
    image = await _upload(db, tmp_path, name="photo.png", mime="image/png", body=_png())
    reference = await _upload(
        db, tmp_path, conversation_id=run.conversation_id, body=b"pinned reference text"
    )
    started, finish = asyncio.Event(), asyncio.Event()
    seen: list[list[BaseMessage]] = []

    class Inspect(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> Inspect:
            return self

        def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
            seen.append([m for m in messages if m.type != "system"])
            return super()._generate(messages, *args, **kwargs)

    class ChangeProjectedInput(AgentMiddleware):
        async def awrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
            messages = []
            for message in request.messages:
                if change == "drop_reference" and isinstance(message.content, list):
                    message = message.model_copy(
                        update={
                            "content": [
                                block
                                for block in message.content
                                if "pinned reference text" not in str(block)
                            ]
                        }
                    )
                if isinstance(message.content, list) and any(
                    "the supplier list from the file" in str(block) for block in message.content
                ):
                    if change == "rewrite_image":
                        blocks = [
                            {**block, "base64": "YWJj"}
                            if isinstance(block, dict) and block.get("type") == "image"
                            else block
                            for block in message.content
                        ]
                        message = message.model_copy(update={"content": blocks})
                    elif change == "drop_attachment":
                        message = message.model_copy(update={"content": message.content[:1]})
                    elif change == "rewrite_attachment":
                        message = message.model_copy(
                            update={"content": [message.content[0], {"type": "text", "text": "x"}]}
                        )
                messages.append(message)
            return await handler(request.override(messages=messages))

    @tool
    async def search() -> str:
        """Wait until the test has sent its instruction."""
        started.set()
        await asyncio.wait_for(finish.wait(), 20)
        return "searched"

    from tests.test_executor import _cfg

    config_for_run = _cfg(
        model_id=model_id,
        thread_id=str(run.conversation_id),
        agent_id=str(run.agent_id),
        user_id=str(TEST_USER_ID),
        attachment_inputs=inputs,
    )

    saver = InMemorySaver()
    graph = create_deep_agent(
        model=Inspect(
            responses=[
                AIMessage(content="", tool_calls=[{"id": "c1", "name": "search", "args": {}}]),
                AIMessage(content="done"),
            ]
        ),
        tools=[search],
        middleware=cast(
            "list[Any]",
            [
                steer.RunSteerMiddleware(CONVERSATION_STEERS, config=config_for_run),
                AttachmentInputMiddleware(inputs, context_window=64000),
                ChangeProjectedInput(),
            ],
        ),
        checkpointer=saver,
    )
    config: RunnableConfig = {
        "configurable": run_configurable(str(run.conversation_id), run.id, OWNER.tenant_id)
    }
    task = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage(content="go")]}, config))
    try:
        await asyncio.wait_for(started.wait(), 20)
        row = await _send(
            db,
            run,
            "이 파일 기준으로",
            attachment_ids=[upload.id, image.id],
            resources=ChatResourceContextRequest(
                resources=[ChatResourceReference(kind="file", id=reference.id)]
            ),
        )
        finish.set()
        await asyncio.wait_for(task, 20)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    instruction = seen[1][-1]
    assert instruction.id == steer_message_id(row.id)
    blocks = instruction.content
    assert isinstance(blocks, list)
    assert blocks[0] == {"type": "text", "text": "이 파일 기준으로"}
    images = [b for b in blocks if isinstance(b, dict) and b.get("type") == "image"]
    if change not in {"drop_attachment", "rewrite_attachment"}:
        assert len(images) == 1
        assert (images[0]["base64"] == "YWJj") == (change == "rewrite_image")
    assert ("the supplier list from the file" in str(blocks[1:])) == (
        change not in {"drop_attachment", "rewrite_attachment"}
    )
    assert await confirmed_steer_ids(
        run.conversation_id, run.id, [row.id], saver=saver, tenant_id=OWNER.tenant_id
    ) == ({row.id} if change is None else set())


@pytest.mark.parametrize(
    "worker",
    ["switched_off_with_files", "switched_off", "no_middleware", "references_switched_off"],
)
async def test_a_worker_that_cannot_project_attachments_leaves_them_for_the_next_run(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: str
) -> None:
    """An instruction accepted with files must not reach the model without them.

    The switch is the emergency stop and the rollout gate: a worker that reads it as off,
    or a run without the attachment middleware, leaves the instruction (and every later
    one, so the order holds) unclaimed. The run's end carries it to the next run, whose
    start handles the files as any run input."""
    import asyncio
    import dataclasses

    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import BaseMessage
    from langchain_core.runnables import RunnableConfig
    from langchain_core.tools import tool
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime import chat_steer_middleware as steer
    from app.services.chat.attachment_inputs import prepare_attachment_inputs
    from app.services.conversation_run_steers import CONVERSATION_STEERS
    from app.tenancy.checkpoint_audit import run_configurable
    from tests.sqlite_test_engine import TestSession
    from tests.test_executor import _cfg

    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    run = await _running(db)
    model_id = await _vision(db, run, True)
    if worker in {"switched_off_with_files", "references_switched_off"}:
        await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"earlier file")
    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", worker == "no_middleware")
    _payload, inputs = await prepare_attachment_inputs(
        db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=OWNER,
        model_id=model_id,
        attachment_ids=None,
        input_payload={"messages": []},
        tag_input=False,
    )
    if worker == "no_middleware":
        inputs = None
    assert (inputs is not None) == (worker != "switched_off" and worker != "no_middleware")
    upload = await _upload(
        db,
        tmp_path,
        body=b"the supplier list from the file",
        conversation_id=run.conversation_id if worker == "references_switched_off" else None,
    )
    started, finish = asyncio.Event(), asyncio.Event()
    seen: list[list[BaseMessage]] = []

    class Inspect(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> Inspect:
            return self

        def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
            seen.append([m for m in messages if m.type != "system"])
            return super()._generate(messages, *args, **kwargs)

    @tool
    async def search() -> str:
        """Wait until the test has sent its instructions."""
        started.set()
        await asyncio.wait_for(finish.wait(), 20)
        return "searched"

    config_for_run = dataclasses.replace(
        _cfg(
            model_id=model_id,
            thread_id=str(run.conversation_id),
            agent_id=str(run.agent_id),
            user_id=str(TEST_USER_ID),
        ),
        attachment_inputs=inputs,
    )
    middleware: list[Any] = [steer.RunSteerMiddleware(CONVERSATION_STEERS, config=config_for_run)]
    if inputs is not None:
        middleware.append(AttachmentInputMiddleware(inputs))
    graph = create_deep_agent(
        model=Inspect(
            responses=[
                AIMessage(content="", tool_calls=[{"id": "c1", "name": "search", "args": {}}]),
                AIMessage(content="done"),
            ]
        ),
        tools=[search],
        middleware=middleware,
        checkpointer=InMemorySaver(),
    )
    config: RunnableConfig = {
        "configurable": run_configurable(str(run.conversation_id), run.id, OWNER.tenant_id)
    }
    task = asyncio.create_task(graph.ainvoke({"messages": [HumanMessage(content="go")]}, config))
    try:
        await asyncio.wait_for(started.wait(), 20)
        monkeypatch.setattr(settings, "chat_steer_attachments_enabled", True)
        with_files = await _send(
            db,
            run,
            "이 파일 기준으로",
            **(
                {
                    "resources": ChatResourceContextRequest(
                        resources=[ChatResourceReference(kind="file", id=upload.id)]
                    )
                }
                if worker == "references_switched_off"
                else {"attachment_ids": [upload.id]}
            ),
        )
        after = await _send(db, run, "그리고 짧게")
        monkeypatch.setattr(settings, "chat_steer_attachments_enabled", worker == "no_middleware")
        finish.set()
        await asyncio.wait_for(task, 20)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert len(seen) == 2
    texts = [str(message.content) for call in seen for message in call]
    assert not any("이 파일 기준으로" in text or "그리고 짧게" in text for text in texts)
    for row in (with_files, after):
        stored = await db.get(ConversationRunSteer, row.id, populate_existing=True)
        assert stored is not None
        assert stored.status == "pending" and stored.delivery_started_at is None


def test_a_retried_quote_is_the_same_instruction_despite_server_labels() -> None:
    """The server fills a quote's label and role when it freezes it; a retry that names
    the same quote must not be refused as a different instruction."""
    from app.schemas.chat_resource_context import FrozenChatResource, FrozenChatResourceContext
    from app.services.steer_inputs import same_references

    conversation, message = uuid.uuid4(), "msg-1"
    frozen = FrozenChatResourceContext(
        resources=[
            FrozenChatResource(
                kind="conversation",
                id=conversation,
                label="Side chat",
                message_id=message,
                quote="인용한 문장",
                message_role="assistant",
                resolved_label="My title",
                mime_type="text/plain",
                source_version="1",
                content_sha256="0" * 64,
                text="인용한 문장",
            )
        ]
    ).model_dump(mode="json")

    def sent(**changes: Any) -> ChatResourceContextRequest:
        values: dict[str, Any] = {
            "kind": "conversation",
            "id": conversation,
            "label": "Side chat",
            "message_id": message,
            "quote": "인용한 문장",
        }
        return ChatResourceContextRequest(
            resources=[ChatResourceReference(**{**values, **changes})]
        )

    assert same_references(frozen, sent())
    assert same_references(frozen, sent(label="Another label"))
    assert not same_references(frozen, sent(quote="다른 문장"))
    assert not same_references(frozen, sent(comment="새 메모"))
    assert not same_references(frozen, None)
    assert same_references(None, None)


async def test_an_unreadable_reference_leaves_only_that_instruction_without_it(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A storage or authorization error while preparing one instruction's files must not
    fail the run, which would fail again on every later run (the claim rolls back)."""
    from app.services import chat_resource_context
    from app.services.steer_inputs import EXTRAS_UNAVAILABLE

    run = await _running(db)
    source = await _upload(db, tmp_path, conversation_id=run.conversation_id, body=b"reference")
    resources = ChatResourceContextRequest(
        resources=[ChatResourceReference(kind="file", id=source.id)]
    )
    row = await _send(db, run, "이 자료 기준으로", resources=resources)

    async def broken(self: Any, frozen: Any) -> None:
        raise OSError("storage unavailable")

    monkeypatch.setattr(chat_resource_context.ChatResourceContextResolver, "reauthorize", broken)
    [claimed] = await claim_steers_for_model(db, conversation_id=run.conversation_id, run_id=run.id)
    staged = await stage_steer_extras(
        db,
        [claimed],
        run_id=run.id,
        conversation_id=run.conversation_id,
        model_id=None,
        message_ids={claimed.id: steer_message_id(claimed.id)},
    )
    assert staged[row.id].context_text == EXTRAS_UNAVAILABLE and staged[row.id].refs == []
