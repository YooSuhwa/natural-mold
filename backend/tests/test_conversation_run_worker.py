from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.streaming import StreamErrorRecord
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.database import SessionTenant
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_attachment import MessageAttachment
from app.services import (
    chat_service,
    conversation_run_service,
    conversation_run_worker,
    conversation_stream_service,
)
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.asyncio
async def test_publish_error_persists_same_event_ids_as_live_broker() -> None:
    ctx = conversation_stream_service.prepare_stream_context(
        uuid.uuid4(),
        run_id="run-error-id-stability",
        tenant=SessionTenant(uuid.uuid4()),
    )
    persisted: list[dict[str, Any]] = []

    async def capture(events: list[dict[str, Any]]) -> None:
        persisted.extend(events)

    ctx = ctx._replace(persist_cb=capture)

    await conversation_run_worker._publish_error(ctx, "boom")

    live_events = list(ctx.broker._buffer)
    assert [event["id"] for event in persisted] == [event["id"] for event in live_events]
    assert [event["event"] for event in persisted] == [event["event"] for event in live_events]


@pytest.mark.asyncio
async def test_cancel_before_running_finalizes_run_as_canceled() -> None:
    """cancel 이 워커 기동 전(queued)에 커밋되면 failed 가 아니라 canceled 로 종료."""
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="cancel before start",
        )
        await conversation_run_service.request_cancel_run(db, run)
        await db.commit()
        run_id = run.id

    executor_called = False

    async def never_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        nonlocal executor_called
        executor_called = True
        if False:
            yield ""

    user = CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="cancel-race-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "x"},
        moldy_source="chat",
        executor_fn=never_stream,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    assert executor_called is False
    async with TestSession() as db:
        refreshed = await db.get(ConversationRun, run_id)
        assert refreshed is not None
        assert refreshed.status == "canceled"
        assert refreshed.error_code is None
        assert refreshed.is_active is False
        assert refreshed.cancellation_acknowledged_at is not None


@pytest.mark.asyncio
async def test_worker_skips_finalization_when_run_already_terminal() -> None:
    """sweep 등이 먼저 terminal 로 보낸 run 은 워커가 재finalize 하지 않는다."""
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="already stale",
        )
        await conversation_run_service.transition_run(
            db,
            run,
            "stale",
            error_code="stale_heartbeat",
            error_message="swept",
        )
        await db.commit()
        run_id = run.id

    async def never_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        raise AssertionError("executor must not run for a terminal run")
        if False:
            yield ""

    user = CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="terminal-guard-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "x"},
        moldy_source="chat",
        executor_fn=never_stream,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    async with TestSession() as db:
        refreshed = await db.get(ConversationRun, run_id)
        assert refreshed is not None
        assert refreshed.status == "stale"
        assert refreshed.error_code == "stale_heartbeat"


@pytest.mark.asyncio
async def test_backfill_turn_attachments_stamps_orphan_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finalize-side wiring (M1): resolve this turn's user message id and stamp
    the send's orphan uploads with it (own session, committed)."""

    conversation_id = await seed_conversation_with_agent()
    upload_id = uuid.uuid4()
    async with TestSession() as db:
        db.add(
            MessageAttachment(
                id=upload_id,
                user_id=TEST_USER_ID,
                conversation_id=conversation_id,
                message_id=None,
                filename="f.png",
                mime_type="image/png",
                size_bytes=3,
                storage_path=f"/tmp/{upload_id}.png",
                url=f"/api/uploads/{upload_id}",
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
            )
        )
        await db.commit()

    async def fake_resolve(_db: object, _conv: object, *, tree: object = None) -> str:
        return "resolved-user-msg-id"

    monkeypatch.setattr(chat_service, "resolve_turn_user_message_id", fake_resolve)

    await conversation_run_worker._backfill_turn_attachments(
        WorkerConversationTarget(conversation_id, unit_context(TEST_USER_ID)), [upload_id]
    )

    async with TestSession() as db:
        row = await db.get(MessageAttachment, upload_id)
        assert row is not None
        assert row.message_id == "resolved-user-msg-id"


@pytest.mark.asyncio
async def test_backfill_runs_after_branch_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2 regression: in the finalize block, the attachment backfill must run
    AFTER branch activation. resolve_turn_user_message_id reads
    ``active_branch_checkpoint_id``; an edit/regenerate run forks a new leaf that
    is activated in the finalize block, so resolving before activation would walk
    the stale branch and mis-link. Guards against silently reverting the order
    (the helpers are correct in isolation; only their ordering here matters)."""

    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="regenerate",
            input_preview="edit with attachment",
        )
        await db.commit()
        run_id = run.id

    call_order: list[str] = []

    async def fake_activate(**_kwargs: Any) -> None:
        call_order.append("activate")

    async def fake_backfill(_conv_id: object, _att_ids: object) -> None:
        call_order.append("backfill")

    monkeypatch.setattr(
        conversation_run_worker, "_activate_latest_branch_leaf_if_needed", fake_activate
    )
    monkeypatch.setattr(conversation_run_worker, "_backfill_turn_attachments", fake_backfill)

    async def empty_stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        if False:
            yield ""

    user = CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="order-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "x"},
        moldy_source="regenerate",
        executor_fn=empty_stream,
        registry=registry,
        attachment_ids=[uuid.uuid4()],
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    assert call_order == ["activate", "backfill"], call_order


@pytest.mark.asyncio
async def test_completed_regenerate_run_persists_latest_branch_leaf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    monkeypatch.setattr(conversation_run_worker, "get_checkpointer", lambda: object())

    async def fake_build_message_tree(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(active_checkpoint_id="ck-new-leaf")

    monkeypatch.setattr(
        conversation_run_worker.thread_branch_service,
        "build_message_tree",
        fake_build_message_tree,
    )

    await conversation_run_worker._activate_latest_branch_leaf_if_needed(
        target=WorkerConversationTarget(conversation_id, unit_context(TEST_USER_ID)),
        moldy_source="regenerate",
        final_status="completed",
    )

    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        assert conversation.active_branch_checkpoint_id == "ck-new-leaf"


@pytest.mark.asyncio
async def test_chat_run_does_not_persist_latest_branch_leaf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id = await seed_conversation_with_agent()

    def fail_get_checkpointer() -> object:
        raise AssertionError("chat run must not inspect branch checkpoints")

    monkeypatch.setattr(conversation_run_worker, "get_checkpointer", fail_get_checkpointer)

    await conversation_run_worker._activate_latest_branch_leaf_if_needed(
        target=WorkerConversationTarget(conversation_id, unit_context(TEST_USER_ID)),
        moldy_source="chat",
        final_status="completed",
    )

    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        assert conversation.active_branch_checkpoint_id is None


def test_redact_run_error_message_masks_injected_secret() -> None:
    secret = "sk-injected-secret-abcdef123456"
    masked = conversation_run_worker._redact_run_error_message(
        f"model call failed: token {secret} at https://gw/v1", {secret}
    )
    assert masked is not None
    assert secret not in masked


def test_redact_run_error_message_blank_returns_none() -> None:
    assert conversation_run_worker._redact_run_error_message("   ", set()) is None


@pytest.mark.asyncio
async def test_interrupted_run_transitions_before_trace_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M8-2 regression: 인터럽트 런은 상태 전이("interrupted" 커밋)가
    finalize_trace(느린 message_events 영속화)보다 먼저 실행되어야 한다.
    승인 카드는 스트림 도중 이미 클라이언트에 flush되므로, 전이가 trace 뒤로
    밀리면 그 사이 도착한 resume이 부모 run을 못 찾아 RESUME_NOT_FOUND로
    튕긴다. (헬퍼 각각은 올바르고 이 순서만이 계약이다 — backfill 순서 테스트와
    같은 방식.)"""

    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="interrupt ordering",
        )
        await db.commit()
        run_id = run.id

    call_order: list[str] = []

    async def fake_finalize_trace(*_args: Any, **_kwargs: Any) -> None:
        call_order.append("finalize_trace")

    async def fake_transition(
        *_args: Any, **_kwargs: Any
    ) -> tuple[None, conversation_run_service.RunStatus]:
        call_order.append("transition")
        return None, "interrupted"

    async def fake_activate(**_kwargs: Any) -> None:
        call_order.append("activate")

    monkeypatch.setattr(
        conversation_run_worker.stream_service, "finalize_trace", fake_finalize_trace
    )
    monkeypatch.setattr(conversation_run_worker, "_transition", fake_transition)
    monkeypatch.setattr(
        conversation_run_worker, "_activate_latest_branch_leaf_if_needed", fake_activate
    )
    monkeypatch.setattr(conversation_run_worker, "has_interrupt_events", lambda _sink: True)
    monkeypatch.setattr(
        conversation_run_worker, "interrupt_id_from_events", lambda _sink: "intr-order"
    )

    async def empty_stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        if False:
            yield ""

    user = CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="intr-order-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "x"},
        moldy_source="chat",
        executor_fn=empty_stream,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    assert call_order == ["transition", "activate", "finalize_trace"], call_order


@pytest.mark.asyncio
async def test_completed_run_keeps_trace_before_transition_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """대조군: 인터럽트가 아닌(완료) 런은 기존 순서 유지 — trace 완결 후 terminal
    전이. M8-2 재정렬이 completed/failed 경로를 건드리지 않았음을 고정한다."""

    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="completed ordering",
        )
        await db.commit()
        run_id = run.id

    call_order: list[str] = []

    async def fake_finalize_trace(*_args: Any, **_kwargs: Any) -> None:
        call_order.append("finalize_trace")

    async def fake_transition(
        *_args: Any, **_kwargs: Any
    ) -> tuple[None, conversation_run_service.RunStatus]:
        call_order.append("transition")
        return None, "completed"

    async def fake_activate(**_kwargs: Any) -> None:
        call_order.append("activate")

    monkeypatch.setattr(
        conversation_run_worker.stream_service, "finalize_trace", fake_finalize_trace
    )
    monkeypatch.setattr(conversation_run_worker, "_transition", fake_transition)
    monkeypatch.setattr(
        conversation_run_worker, "_activate_latest_branch_leaf_if_needed", fake_activate
    )

    async def empty_stream(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        if False:
            yield ""

    user = CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="done-order-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "x"},
        moldy_source="chat",
        executor_fn=empty_stream,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    assert call_order == ["finalize_trace", "transition", "activate"], call_order


async def _run_once(
    prompt: str,
    title: str,
    *,
    refused: bool = False,
    failure: Exception | None = None,
    streamed: bool = False,
) -> tuple[ConversationRun, str | None]:
    """Run a chat turn whose request was (or was not) refused; return the run and the title."""
    from app.guardrails import history

    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        conv.title = title
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview=prompt,
        )
        await db.commit()
        run_id = run.id

    async def stream(*_args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        seen = history._refused_input.get()
        assert seen is not None
        if refused:
            seen.append(prompt[:500])
        if failure is not None and streamed:
            kwargs["error_sink"].append(
                StreamErrorRecord(failure, public_stream_error_message(failure))
            )
        elif failure is not None:
            raise failure
        if False:
            yield ""

    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test User", is_super_user=True)
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="refused-input-worker")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": prompt},
        moldy_source="chat",
        executor_fn=stream,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task
    async with TestSession() as db:
        finished = await db.get(ConversationRun, run_id)
        conv = await db.get(Conversation, conversation_id)
        assert finished is not None and conv is not None
        return finished, conv.title


async def _read_run(client: AsyncClient, run: ConversationRun) -> dict[str, Any]:
    response = await client.get(f"/api/conversations/{run.conversation_id}/runs/{run.id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
async def test_a_failed_run_hides_the_cause_from_people_and_logs_it(
    client: AsyncClient, caplog: pytest.LogCaptureFixture, streamed: bool
) -> None:
    raw = "upstream internal.example.test refused"

    run, _ = await _run_once("hi", "제목", failure=RuntimeError(raw), streamed=streamed)

    generic = "응답 생성 중 오류가 발생했습니다."
    assert (run.status, run.error_message) == ("failed", generic)
    assert (await _read_run(client, run))["error_message"] == generic
    assert raw in caplog.text


@pytest.mark.asyncio
async def test_a_failure_written_for_people_still_reaches_them(client: AsyncClient) -> None:
    guidance = "모델에 연결한 키를 확인해 주세요."

    run, _ = await _run_once("hi", "제목", failure=AppError("MODEL_KEY", guidance))

    assert (await _read_run(client, run))["error_message"] == guidance


@pytest.mark.asyncio
async def test_a_run_saved_with_raw_text_is_read_without_it(client: AsyncClient) -> None:
    run, _ = await _run_once("hi", "제목", failure=RuntimeError("down"))
    async with TestSession() as db:
        saved = await db.get(ConversationRun, run.id)
        assert saved is not None
        saved.error_message = "Error code: 500 - {'message': 'http://internal.example.test:8080'}"
        await db.commit()

    assert (await _read_run(client, run))["error_message"] == "응답 생성 중 오류가 발생했습니다."


@pytest.mark.asyncio
async def test_a_refused_request_leaves_the_preview_and_the_auto_title() -> None:
    from app.services.chat.chat_execution_preparation import conversation_title_from_content
    from app.services.conversation_run_delivery import REFUSED_INPUT_PREVIEW

    prompt = "이 키로 호출해: sk-abcdefghijklmnopqrstuvwx"

    run, title = await _run_once(prompt, conversation_title_from_content(prompt), refused=True)

    assert run.status == "completed"
    assert run.input_preview == REFUSED_INPUT_PREVIEW
    assert title == "새 대화"


@pytest.mark.asyncio
async def test_a_title_the_user_chose_survives_a_refused_request() -> None:
    from app.services.conversation_run_delivery import REFUSED_INPUT_PREVIEW

    run, title = await _run_once("거부된 요청", "내가 정한 제목", refused=True)

    assert run.input_preview == REFUSED_INPUT_PREVIEW
    assert title == "내가 정한 제목"


@pytest.mark.asyncio
async def test_an_ordinary_run_keeps_its_preview_and_title() -> None:
    run, title = await _run_once("보통 요청", "보통 요청", refused=False)

    assert run.input_preview == "보통 요청"
    assert title == "보통 요청"


@pytest.mark.asyncio
async def test_a_refused_approval_resume_clears_the_request_on_the_run_it_continues() -> None:
    from app.services.conversation_run_delivery import (
        REFUSED_INPUT_PREVIEW,
        _forget_refused_input,
    )

    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        first = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="승인 뒤에 거부된 요청",
        )
        await conversation_run_service.transition_run(db, first, "running")
        await conversation_run_service.transition_run(db, first, "interrupted")
        resume = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="resume",
            input_preview=None,
            parent_run_id=first.id,
        )
        await db.commit()
        first_id, resume_id = first.id, resume.id

    await _forget_refused_input(
        WorkerConversationTarget(conversation_id, unit_context(TEST_USER_ID)), resume_id
    )

    async with TestSession() as db:
        origin = await db.get(ConversationRun, first_id)
        assert origin is not None
        assert origin.input_preview == REFUSED_INPUT_PREVIEW


@pytest.mark.asyncio
async def test_regenerate_refusal_clears_matching_run_preview_and_auto_title() -> None:
    from app.services.conversation_run_delivery import REFUSED_INPUT_PREVIEW, _forget_refused_input

    conversation_id = await seed_conversation_with_agent()
    preview = "request refused on regeneration"
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        conv.title = preview
        first = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview=preview,
        )
        await conversation_run_service.transition_run(db, first, "running")
        await conversation_run_service.transition_run(db, first, "completed")
        regen = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="regenerate",
            input_preview=None,
        )
        await db.commit()
        first_id, regen_id = first.id, regen.id

    await _forget_refused_input(
        WorkerConversationTarget(conversation_id, unit_context(TEST_USER_ID)), regen_id, preview
    )

    async with TestSession() as db:
        original = await db.get(ConversationRun, first_id)
        conversation = await db.get(Conversation, conversation_id)
        assert original and original.input_preview == REFUSED_INPUT_PREVIEW
        assert conversation and conversation.title == "새 대화"


@pytest.mark.asyncio
async def test_refusal_resend_records_only_provider_names_and_exposes_a_run_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.database import tenant_session
    from app.guardrails import refusal_audit
    from app.models.audit_event import AuditEvent
    from app.schemas.conversation_run import ConversationRunResponse

    context = unit_context(TEST_USER_ID)
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        first = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=context,
            source="chat",
            input_preview="private request",
        )
        await db.commit()
        run_id = first.id
    monkeypatch.setattr(
        refusal_audit, "tenant_session", lambda ctx: tenant_session(ctx, maker=TestSession)
    )
    await refusal_audit.record_refusal_resend(
        context, str(conversation_id), str(run_id), "one", "two"
    )
    async with TestSession() as db:
        run = await db.get(ConversationRun, run_id)
        assert run is not None
        assert ConversationRunResponse.model_validate(run).refusal_retried
        audit = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "model.refusal_retry")
        )
        assert audit and audit.run_id == str(run_id)
        assert audit.event_metadata == {"source_provider": "one", "destination_provider": "two"}
