"""The wait cancel API and the input cancel API on one conversation never deadlock (2-A20b).

Both take the conversation execution lock before the wait row (2-5), so whichever
locks the conversation first finishes and the other waits for it. Each test holds the
first path inside its transaction, after its locks, while the second one starts.
"""

from __future__ import annotations

import uuid
from typing import Any

import anyio
import pytest
from fastapi import HTTPException

from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_queue_mutations, conversation_run_queue_service
from app.services import tool_connection_waits as wait_service
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration

_HOLD_SECONDS = 0.5


async def _held_input(session_factory: Any) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    user_id, agent_id, conversation_id = await _seed_conversation(session_factory)
    input_id = await _enqueue(
        session_factory, user_id=user_id, conversation_id=conversation_id, request_id="held"
    )
    async with session_factory() as db:
        wait = ToolConnectionWait(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            conversation_id=conversation_id,
            agent_id=agent_id,
            user_id=user_id,
            target_kind="input",
            input_id=input_id,
            requirements=[],
            status="waiting",
        )
        db.add(wait)
        await db.commit()
        return user_id, conversation_id, input_id, wait.id


def _pausing(real: Any, entered: anyio.Event) -> Any:
    async def pause(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await anyio.sleep(_HOLD_SECONDS)
        return await real(*args, **kwargs)

    return pause


async def _final(session_factory: Any, input_id: uuid.UUID, wait_id: uuid.UUID) -> tuple[str, str]:
    async with session_factory() as db:
        queued = await db.get(ConversationRunInput, input_id)
        wait = await db.get(ToolConnectionWait, wait_id)
        assert queued is not None and wait is not None
        return queued.status, wait.status


@pytest.mark.asyncio
async def test_input_cancel_first_then_wait_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    session_factory, engine = _postgres_session_factory()
    user_id, conversation_id, input_id, wait_id = await _held_input(session_factory)
    context = unit_context(user_id)
    entered = anyio.Event()
    # The input cancel holds the conversation and input locks, then reaches the wait row.
    monkeypatch.setattr(
        conversation_run_queue_mutations,
        "cancel_input_waits",
        _pausing(conversation_run_queue_mutations.cancel_input_waits, entered),
    )
    ended: list[bool] = []

    async def cancel_input() -> None:
        async with session_factory() as db:
            await conversation_run_queue_service.delete_pending_input(
                db,
                conversation_id=conversation_id,
                input_id=input_id,
                context=context,
                expected_revision=1,
            )
            await db.commit()

    async def cancel_wait() -> None:
        await entered.wait()
        async with session_factory() as db:
            canceled = await wait_service.cancel_wait(
                db, context=context, conversation_id=conversation_id, wait_id=wait_id
            )
            await db.commit()
            ended.append(canceled.ended)

    try:
        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(cancel_input)
                task_group.start_soon(cancel_wait)
        assert ended == [False]
        assert await _final(session_factory, input_id, wait_id) == ("canceled", "canceled")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_wait_cancel_first_then_input_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    session_factory, engine = _postgres_session_factory()
    user_id, conversation_id, input_id, wait_id = await _held_input(session_factory)
    context = unit_context(user_id)
    entered = anyio.Event()
    # The wait cancel holds the conversation and wait locks, then cancels the input.
    monkeypatch.setattr(
        wait_service,
        "delete_pending_input",
        _pausing(wait_service.delete_pending_input, entered),
    )
    refused: list[int] = []

    async def cancel_wait() -> None:
        async with session_factory() as db:
            await wait_service.cancel_wait(
                db, context=context, conversation_id=conversation_id, wait_id=wait_id
            )
            await db.commit()

    async def cancel_input() -> None:
        await entered.wait()
        async with session_factory() as db:
            try:
                await conversation_run_queue_service.delete_pending_input(
                    db,
                    conversation_id=conversation_id,
                    input_id=input_id,
                    context=context,
                    expected_revision=1,
                )
            except HTTPException as exc:
                refused.append(exc.status_code)
                await db.rollback()

    try:
        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(cancel_wait)
                task_group.start_soon(cancel_input)
        assert refused == [409]
        assert await _final(session_factory, input_id, wait_id) == ("canceled", "canceled")
    finally:
        await engine.dispose()
