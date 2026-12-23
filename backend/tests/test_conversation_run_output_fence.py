from __future__ import annotations

import uuid

import pytest

from app.authz.conversation_scope import require_conversation_agent_id
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services import conversation_run_service, conversation_stream_service, trace_storage
from app.services.conversation_run_delivery import (
    _publish_error,
    _publish_message_end,
    _publish_stale,
)
from app.services.conversation_run_fence import (
    RunFence,
    RunOwnershipLost,
    claim_run_owner,
    run_fence_scope,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent


async def _owned_run() -> RunFence:
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="fence",
        )
        await conversation_run_service.transition_run(db, run, "running", worker_instance_id="one")
        fence = claim_run_owner(run, "one")
        await db.commit()
        return fence


@pytest.mark.asyncio
async def test_replaced_worker_cannot_persist_publish_or_finalize() -> None:
    original = await _owned_run()
    run_id = str(original.run_id)
    ctx = conversation_stream_service.prepare_stream_context(
        original.conversation_id, run_id=run_id, tenant=original.tenant
    )
    with run_fence_scope(original):
        await ctx.persist_cb([{"id": "ack", "event": "status", "data": {}}])
    async with TestSession() as db:
        run = await db.get(ConversationRun, original.run_id, with_for_update=True)
        assert run is not None
        successor = claim_run_owner(run, "two")
        await db.commit()
    with run_fence_scope(original):
        with pytest.raises(RunOwnershipLost):
            await ctx.persist_cb([{"id": "late", "event": "content_delta", "data": {}}])
        with pytest.raises(RunOwnershipLost):
            await _publish_error(ctx, "late error")
        with pytest.raises(RunOwnershipLost):
            await _publish_message_end(ctx, status="canceled")
        with pytest.raises(RunOwnershipLost):
            await _publish_stale(ctx, reason="worker_shutdown")
        with pytest.raises(RunOwnershipLost):
            await conversation_stream_service.finalize_trace(
                original.conversation_id, run_id, [], [], [], success=False, tenant=original.tenant
            )
    assert ctx.broker.last_event_id is None
    with run_fence_scope(successor):
        await ctx.persist_cb([{"id": "second", "event": "status", "data": {}}])
        with pytest.raises(RunOwnershipLost):
            await conversation_stream_service.finalize_trace(
                uuid.uuid4(), run_id, [], [], [], success=False, tenant=successor.tenant
            )
    async with TestSession() as db:
        record = await trace_storage.get_trace_by_msg_id(db, run_id)
        assert record is not None and record.status == "streaming"
        assert [e["id"] for e in record.events] == ["ack", "second"]


@pytest.mark.asyncio
async def test_cancel_intent_blocks_content_but_owner_persists_terminal_marker() -> None:
    owner = await _owned_run()
    ctx = conversation_stream_service.prepare_stream_context(
        owner.conversation_id, run_id=str(owner.run_id), tenant=owner.tenant
    )
    async with TestSession() as db:
        run = await db.get(ConversationRun, owner.run_id, with_for_update=True)
        assert run is not None
        await conversation_run_service.request_cancel_run(db, run)
        await db.commit()
    with run_fence_scope(owner):
        with pytest.raises(RunOwnershipLost):
            await ctx.persist_cb([{"id": "late", "event": "content_delta", "data": {}}])
        await _publish_message_end(ctx, status="canceled")
    assert ctx.broker.last_event_id == f"{owner.run_id}-canceled"
    async with TestSession() as db:
        record = await trace_storage.get_trace_by_msg_id(db, str(owner.run_id))
        assert record is not None
        assert [event["id"] for event in record.events] == [ctx.broker.last_event_id]


@pytest.mark.asyncio
async def test_only_committed_terminal_decision_can_finalize_fenced_output() -> None:
    fence = await _owned_run()
    run_id = str(fence.run_id)
    ctx = conversation_stream_service.prepare_stream_context(
        fence.conversation_id, run_id=run_id, tenant=fence.tenant
    )
    with run_fence_scope(fence):
        await ctx.persist_cb([{"id": "first", "event": "status", "data": {}}])

        async def finalize(status: str) -> None:
            await conversation_stream_service.finalize_trace(
                fence.conversation_id,
                run_id,
                [],
                [],
                [],
                success=status == "completed",
                run_status=status,
                tenant=fence.tenant,
            )

        with pytest.raises(RunOwnershipLost):
            await finalize("completed")
        async with TestSession() as db:
            run = await db.get(ConversationRun, fence.run_id, with_for_update=True)
            assert run is not None
            await conversation_run_service.transition_run(db, run, "stale")
            await db.commit()
        with pytest.raises(RunOwnershipLost):
            await finalize("completed")
        await finalize("stale")
    async with TestSession() as db:
        record = await trace_storage.get_trace_by_msg_id(db, run_id)
        assert record is not None and record.status == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["cancel", "steer", "replacement", "still_running", "shutdown"])
async def test_rejected_checkpoint_only_acknowledges_own_pending_cancel(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import asyncio
    from collections.abc import AsyncGenerator

    from app.dependencies import CurrentUser
    from app.services import conversation_run_execution, conversation_run_worker
    from app.services.conversation_run_fence import lock_run_fence
    from app.services.prepared_conversation_start import PreparedRunStart
    from tests.authz.run_fixture_config import run_fixture_config

    owner = await _owned_run()
    cfg = await run_fixture_config(owner.run_id, TestSession)
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id=owner.worker_instance_id)

    async def started(**kwargs: object):
        async with TestSession() as db:
            current = await db.get_one(ConversationRun, owner.run_id)
            db.expunge(current)
            return PreparedRunStart(current, True), cfg, kwargs["input_payload"]

    async def pause_poll(*args: object) -> None:
        await asyncio.Event().wait()

    entered = False

    async def checkpoint(*args: object, **kwargs: object) -> AsyncGenerator[str, None]:
        nonlocal entered
        entered = True
        async with TestSession() as db:
            run = await lock_run_fence(db, owner)
            if mode == "replacement":
                claim_run_owner(run, owner.worker_instance_id)
            if mode == "still_running":
                raise RunOwnershipLost()
            reason = mode if mode in {"shutdown", "steer"} else "stop"
            await conversation_run_service.request_cancel_run(db, run, reason=reason)
            await db.commit()
            await lock_run_fence(db, owner)
        yield "unreachable"

    monkeypatch.setattr(conversation_run_execution, "prepare_owned_start", started)
    monkeypatch.setattr(conversation_run_worker, "_heartbeat_until_terminal", pause_poll)
    ctx = await conversation_run_worker.start_conversation_run(
        run_id=owner.run_id,
        conversation_id=owner.conversation_id,
        cfg=cfg,
        user=CurrentUser(
            id=TEST_USER_ID, email="test@example.com", name="Test", is_super_user=True
        ),
        input_payload={},
        moldy_source="chat",
        executor_fn=checkpoint,
        registry=registry,
        recovery_fence=owner,
    )
    task = registry.get(owner.run_id)
    assert task is not None
    await asyncio.wait_for(task, timeout=5)
    assert entered
    async with TestSession() as db:
        durable = await db.get_one(ConversationRun, owner.run_id)
        record = await trace_storage.get_trace_by_msg_id(db, str(owner.run_id))
        if mode in {"cancel", "steer"}:
            assert durable.status == "canceled" and not durable.is_active
            assert ctx.broker.last_event_id == f"{owner.run_id}-canceled"
            assert record and [event["id"] for event in record.events] == [ctx.broker.last_event_id]
        else:
            assert durable.status == ("running" if mode == "still_running" else "canceling")
            assert durable.is_active and record is None and not ctx.broker.last_event_id


@pytest.mark.asyncio
async def test_fenced_resume_requires_the_exact_approved_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections.abc import AsyncGenerator
    from dataclasses import replace

    from langgraph.types import Command

    from app.agent_runtime import langgraph_stream_execution as stream
    from app.agent_runtime.run_recovery_checkpoint import RecoveryCheckpointBlocked
    from tests.authz.run_fixture_config import run_fixture_config

    owner = replace(
        await _owned_run(), contract_version=1, chat_resume=True, resume_parent=uuid.uuid4()
    )
    cfg = replace(await run_fixture_config(owner.run_id, TestSession), checkpoint_id="approved")
    cfg.org_context = replace(cfg.org_context, is_super_user=True)
    response = {"interrupt": {"decisions": [{"type": "approve"}]}}
    command = Command(resume=response)

    async def prepare(*args: object, **kwargs: object):
        return object(), [], {}

    async def capture(*args: object, **kwargs: object) -> AsyncGenerator[str, None]:
        assert kwargs["actual_input"] is command
        yield "resumed"

    monkeypatch.setattr(stream, "langgraph_attr", lambda name: prepare)
    monkeypatch.setattr(stream, "_stream_langgraph_body", capture)

    async def invoke(value: Command, run: uuid.UUID = owner.run_id, source: str = "resume"):
        return [
            chunk
            async for chunk in stream._stream_langgraph_with_secrets(
                cfg, messages_history=[], stream_input=value, run_id=str(run), moldy_source=source
            )
        ]

    with run_fence_scope(owner):
        with pytest.raises(RecoveryCheckpointBlocked):
            await invoke(command)
        from app.chat_recovery.admitted_resume import admitted_resume

        with admitted_resume(owner.run_id, cfg, response, parent=owner.resume_parent):
            assert await invoke(command) == ["resumed"]
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command, uuid.uuid4())
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command, source="chat")
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(Command(resume=response, update={"messages": []}))
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(Command(resume=response, goto="other"))
            foreign = replace(owner, tenant=replace(owner.tenant, org_id=uuid.uuid4()))
            with run_fence_scope(foreign), pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command)
            cfg.org_context = replace(cfg.org_context, is_super_user=False)
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command)
            cfg.org_context = replace(cfg.org_context, is_super_user=True)
            cfg.checkpoint_id = "other"
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command)
            cfg.checkpoint_id = "approved"
            response["interrupt"]["decisions"][0]["type"] = "reject"
            with pytest.raises(RecoveryCheckpointBlocked):
                await invoke(command)


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True])
async def test_cancel_during_skill_resume_before_heartbeat(monkeypatch, replaced):
    from dataclasses import replace

    from app.dependencies import CurrentUser
    from app.services import conversation_run_execution as execution
    from app.services.conversation_run_fence import lock_run_fence
    from app.services.conversation_run_worker import RunTaskRegistry, start_conversation_run
    from tests.authz.run_fixture_config import run_fixture_config

    original = replace(await _owned_run(), skill_policy_mode="enforce")
    run_id = original.run_id
    registry = RunTaskRegistry(worker_instance_id=original.worker_instance_id)

    async def cancel_and_check(**kwargs):
        async with TestSession() as db:
            run = await lock_run_fence(db, original)
            if replaced:
                claim_run_owner(run, "successor")
            await conversation_run_service.request_cancel_run(db, run)
            await db.commit()
            await lock_run_fence(db, original)
        pytest.fail("canceled run was allowed to start")

    monkeypatch.setattr(execution, "prepare_owned_start", cancel_and_check)
    await start_conversation_run(
        run_id=run_id,
        conversation_id=original.conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=CurrentUser(
            id=TEST_USER_ID, email="test@test.com", name="Test User", is_super_user=True
        ),
        input_payload={"content": "x"},
        moldy_source="chat",
        executor_fn=lambda **kw: pytest.fail("ran after cancellation"),
        registry=registry,
        recovery_fence=original,
    )
    task = registry.get(run_id)
    if task is not None:
        await task
    async with TestSession() as db:
        saved = await db.get_one(ConversationRun, run_id)
        assert saved.status == ("canceling" if replaced else "canceled")
        assert saved.is_active == replaced
        assert (saved.cancellation_acknowledged_at is None) == replaced
