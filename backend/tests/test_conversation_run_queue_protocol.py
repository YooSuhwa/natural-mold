from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.dependencies import CurrentUser
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_run_worker,
)
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import input_for_command


def queued_turn(cid: uuid.UUID, run_id: str, text: str, strategy: str = "enqueue") -> dict:
    return ag_ui_run_input(
        cid,
        runId=run_id,
        messages=[{"id": "message", "role": "user", "content": text}],
        forwardedProps={"moldy": {"strategy": strategy}},
    )


@pytest.mark.asyncio
async def test_interrupt_persists_correction_and_cancellation_in_one_request(
    client: AsyncClient,
    detached_reader: list[str],
    db: AsyncSession,
) -> None:
    # Given an active predecessor owned by the conversation user.
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    active = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=unit_context(TEST_USER_ID),
        source="chat",
        input_preview="old direction",
    )
    await conversation_run_service.transition_run(
        db,
        active,
        "running",
        worker_instance_id="remote-owner",
    )
    await db.commit()

    # When the client sends a correction with interrupt semantics.
    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=queued_turn(
            conversation_id, "steer-command", "use the corrected direction", "interrupt"
        ),
    )

    # Then correction remains pending while durable cancellation awaits owner ack.
    assert response.status_code == 200
    await db.refresh(active)
    assert active.status == "canceling"
    assert active.cancel_reason == "steer"
    assert detached_reader == ["steer-command"]
    queued = await input_for_command(db, conversation_id, "steer-command")
    assert queued.run_id is None
    assert queued.priority == 100


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_interrupt_api_dispatches_correction_only_after_owner_ack(
    client: AsyncClient,
    detached_reader: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a local owning worker that records an effect before blocking.
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        predecessor = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="old direction",
        )
        await db.commit()
        predecessor_id = predecessor.id

    predecessor_entered = anyio.Event()
    predecessor_effect_recorded = anyio.Event()
    correction_started: asyncio.Future[asyncio.Task[Any]] = (
        asyncio.get_running_loop().create_future()
    )
    correction_payloads: list[dict[str, Any]] = []

    async def predecessor_executor(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        predecessor_effect_recorded.set()
        predecessor_entered.set()
        await anyio.sleep_forever()
        if False:
            yield ""

    async def correction_executor(
        _cfg: Any,
        input_payload: dict[str, Any],
        **_kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        task = asyncio.current_task()
        assert task is not None
        correction_started.set_result(task)
        assert predecessor_effect_recorded.is_set()
        correction_payloads.append(input_payload)
        if False:
            yield ""

    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="api-owner")
    conversation_run_worker.reset_run_task_registry_for_tests(registry)
    monkeypatch.setattr(
        conversation_run_queue_worker,
        "execute_agent_stream_langgraph",
        correction_executor,
    )
    await conversation_run_worker.start_conversation_run(
        run_id=predecessor_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(predecessor_id, TestSession),
        user=CurrentUser(id=TEST_USER_ID, email="owner@test", name="Owner"),
        input_payload={"messages": [{"role": "user", "content": "old"}]},
        moldy_source="chat",
        executor_fn=predecessor_executor,
        registry=registry,
    )
    predecessor_task = registry.get(predecessor_id)
    assert predecessor_task is not None
    with anyio.fail_after(15):
        await predecessor_entered.wait()

    # When the API accepts an interrupt correction.
    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=queued_turn(conversation_id, "durable-handoff", "corrected", "interrupt"),
    )
    assert response.status_code == 200
    assert detached_reader == ["durable-handoff"]
    await predecessor_task

    # Then the predecessor acknowledges cancellation before the correction is claimed.
    # A completed worker is removed from the registry. Join the actual worker
    # observed by the executor, even when it finishes before the HTTP caller.
    with anyio.fail_after(15):
        successor_task = await correction_started
        await successor_task
    async with TestSession() as db:
        acknowledged = await db.get(ConversationRun, predecessor_id)
        queued = await input_for_command(db, conversation_id, "durable-handoff")
        assert acknowledged is not None
        assert queued is not None and queued.run_id is not None
        successor = await db.get(ConversationRun, queued.run_id)
    assert acknowledged.status == "canceled"
    assert acknowledged.cancellation_acknowledged_at is not None
    assert queued.claimed_at is not None
    assert queued.claimed_at >= acknowledged.cancellation_acknowledged_at
    assert successor is not None and successor.status == "completed"
    assert len(correction_payloads) == 1
    assert correction_payloads[0]["messages"][0]["content"] == "corrected"


@pytest.mark.asyncio
async def test_enqueue_request_retry_returns_same_durable_input(
    client: AsyncClient,
    detached_reader: list[str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an idle conversation and dispatch held before claim.
    conversation_id = await seed_conversation_with_agent()

    async def hold_dispatch(_conversation_id: uuid.UUID):
        return None

    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.dispatch_next_for_conversation",
        hold_dispatch,
    )
    payload = queued_turn(conversation_id, "enqueue", "durable")

    # When the identical accepted request is retried.
    first = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=payload,
    )
    second = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=payload,
    )

    # Then both responses bind to one persisted input and no run is duplicated.
    assert first.status_code == 200
    assert second.status_code == 200
    assert detached_reader == ["enqueue", "enqueue"]
    rows = list(
        (
            await db.execute(
                select(ConversationRunInput).where(
                    ConversationRunInput.conversation_id == conversation_id
                )
            )
        ).scalars()
    )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_enqueue_does_not_cancel_same_process_active_run(
    client: AsyncClient,
    detached_reader: list[str],
) -> None:
    # Given a healthy active worker registered in this process.
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        active = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="active",
        )
        await db.commit()
        active_id = active.id
    entered = anyio.Event()

    async def blocked_executor(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        entered.set()
        await anyio.sleep_forever()
        if False:
            yield ""

    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="enqueue-owner")
    conversation_run_worker.reset_run_task_registry_for_tests(registry)
    await conversation_run_worker.start_conversation_run(
        run_id=active_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(active_id, TestSession),
        user=CurrentUser(id=TEST_USER_ID, email="owner@test", name="Owner"),
        input_payload={"messages": [{"role": "user", "content": "active"}]},
        moldy_source="chat",
        executor_fn=blocked_executor,
        registry=registry,
    )
    task = registry.get(active_id)
    assert task is not None
    with anyio.fail_after(2):
        await entered.wait()

    # When an ordinary follow-up is enqueued through the real route.
    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=queued_turn(conversation_id, "ordinary-enqueue", "later", "enqueue"),
    )

    # Then no process-local or durable cancellation is issued.
    assert response.status_code == 200
    assert detached_reader == ["ordinary-enqueue"]
    async with TestSession() as inspection:
        queued = await input_for_command(inspection, conversation_id, "ordinary-enqueue")
        assert queued.status == "pending"
    assert not task.done()
    async with TestSession() as db:
        await conversation_run_queue_service.pause_queue(
            db,
            conversation_id=conversation_id,
            context=unit_context(TEST_USER_ID),
        )
        durable_active = await db.get(ConversationRun, active_id, with_for_update=True)
        assert durable_active is not None
        assert durable_active.status == "running"
        assert durable_active.cancel_reason is None
        await conversation_run_service.request_cancel_run(db, durable_active, reason="stop")
        await db.commit()
    registry.request_cancel(active_id, reason="stop")
    await task


@pytest.mark.asyncio
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_interrupt_retry_does_not_cancel_its_resulting_run(
    client: AsyncClient,
    detached_reader: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an active predecessor and a correction executor that remains running.
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        predecessor = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="active",
        )
        await db.commit()
        predecessor_id = predecessor.id
    predecessor_entered = anyio.Event()
    correction_entered = anyio.Event()

    async def predecessor_executor(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        predecessor_entered.set()
        await anyio.sleep_forever()
        if False:
            yield ""

    async def correction_executor(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        correction_entered.set()
        await anyio.sleep_forever()
        if False:
            yield ""

    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="retry-owner")
    conversation_run_worker.reset_run_task_registry_for_tests(registry)
    monkeypatch.setattr(
        conversation_run_queue_worker,
        "execute_agent_stream_langgraph",
        correction_executor,
    )
    await conversation_run_worker.start_conversation_run(
        run_id=predecessor_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(predecessor_id, TestSession),
        user=CurrentUser(id=TEST_USER_ID, email="owner@test", name="Owner"),
        input_payload={"messages": [{"role": "user", "content": "active"}]},
        moldy_source="chat",
        executor_fn=predecessor_executor,
        registry=registry,
    )
    with anyio.fail_after(15):
        await predecessor_entered.wait()
    payload = queued_turn(conversation_id, "retry-interrupt", "correction", "interrupt")

    # When the accepted interrupt is delivered, starts, and the request is retried.
    first = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=payload,
    )
    assert first.status_code == 200, first.text
    with anyio.fail_after(3):
        await correction_entered.wait()
    second = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json=payload,
    )

    # Then replay returns the same input without canceling its resulting run.
    assert first.status_code == 200 and second.status_code == 200
    assert detached_reader == ["retry-interrupt", "retry-interrupt"]
    active_ids = registry.active_run_ids()
    assert len(active_ids) == 1
    successor_id = next(iter(active_ids))
    successor_task = registry.get(successor_id)
    assert successor_task is not None and not successor_task.done()
    async with TestSession() as db:
        queued = await input_for_command(db, conversation_id, "retry-interrupt")
        assert queued.run_id == successor_id
        successor = await db.get(ConversationRun, successor_id, with_for_update=True)
        assert successor is not None
        assert successor.status == "running"
        assert successor.cancel_reason is None
        await conversation_run_service.request_cancel_run(db, successor, reason="stop")
        await db.commit()
    registry.request_cancel(successor_id, reason="stop")
    await successor_task


@pytest.mark.asyncio
async def test_interrupt_cannot_combine_with_a_fork_or_mutate_the_branch(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    body = queued_turn(conversation_id, "interrupt-edit", "edit", "interrupt")
    body["forwardedProps"]["moldy"].update(operation="edit", checkpointId="ck-old")
    response = await client.post(f"/api/conversations/{conversation_id}/ag-ui/runs", json=body)
    assert response.status_code == 422
    assert await db.get(AgUiCommandReceipt, (conversation_id, "interrupt-edit")) is None
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None and conversation.active_branch_checkpoint_id is None
