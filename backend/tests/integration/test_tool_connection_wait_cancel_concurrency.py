"""The wait cancel API, the input cancel API and the expiry of an input wait on one
conversation never deadlock (2-A20b, 2-5 lock order).

All take the conversation execution lock before the wait row (2-5), so whichever
locks the conversation first finishes and the other waits for it. Each test holds the
first path inside its transaction, after its locks, while the second one starts.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import anyio
import pytest
from fastapi import HTTPException

from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_queue_mutations, conversation_run_queue_service
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_worker as worker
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


async def _expiring(
    session_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, cleanup.EndingWait]:
    """A held input whose wait has expired, read by the cleanup; its wake-up does nothing."""
    user_id, conversation_id, input_id, wait_id = await _held_input(session_factory)
    monkeypatch.setattr(cleanup, "async_session", session_factory)

    async def no_wake(conversation_id: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(worker, "dispatch_next_for_conversation", no_wake)
    async with session_factory() as db:
        wait = await db.get_one(ToolConnectionWait, wait_id)
        wait.expires_at = utc_now_naive() - timedelta(seconds=1)
        await db.commit()
        [ending] = [
            found
            for found in await cleanup.cleanup_candidates(db, TEST_TENANT_ID, limit=1000)
            if found.id == wait_id
        ]
    return user_id, conversation_id, input_id, wait_id, ending


def _pause_after_first_lock(monkeypatch: pytest.MonkeyPatch, entered: anyio.Event) -> None:
    """The expiry holds whichever lock it takes first while the other path starts."""
    paused = {"done": False}
    for name in ("lock_conversation_first", "_lock_wait"):
        real = getattr(cleanup, name)

        async def holding(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            result = await _real(*args, **kwargs)
            if not paused["done"]:
                paused["done"] = True
                entered.set()
                await anyio.sleep(_HOLD_SECONDS)
            return result

        monkeypatch.setattr(cleanup, name, holding)


@pytest.mark.asyncio
async def test_expiry_first_then_input_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """The expiry cancels the input and ends its wait; the input cancel that waited for
    it finds the input already canceled."""
    session_factory, engine = _postgres_session_factory()
    user_id, conversation_id, input_id, wait_id, ending = await _expiring(
        session_factory, monkeypatch
    )
    context = unit_context(user_id)
    entered = anyio.Event()
    _pause_after_first_lock(monkeypatch, entered)
    refused: list[int] = []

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
                task_group.start_soon(cleanup.end_wait, ending)
                task_group.start_soon(cancel_input)
        assert refused == [409]
        assert await _final(session_factory, input_id, wait_id) == ("canceled", "expired")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_input_cancel_first_then_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The input cancel ends the input and its wait; the expiry that waited for it finds
    the wait no longer active and leaves it."""
    session_factory, engine = _postgres_session_factory()
    user_id, conversation_id, input_id, wait_id, ending = await _expiring(
        session_factory, monkeypatch
    )
    context = unit_context(user_id)
    entered = anyio.Event()
    monkeypatch.setattr(
        conversation_run_queue_mutations,
        "cancel_input_waits",
        _pausing(conversation_run_queue_mutations.cancel_input_waits, entered),
    )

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

    async def expire() -> None:
        await entered.wait()
        await cleanup.end_wait(ending)

    try:
        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(cancel_input)
                task_group.start_soon(expire)
        assert await _final(session_factory, input_id, wait_id) == ("canceled", "canceled")
    finally:
        await engine.dispose()
