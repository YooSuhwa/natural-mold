"""Following a run's committed events from another process, one step at a time.

The writer here commits only while the reader sleeps: the SQLite test database is one
shared connection.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import literal
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import conversation_read_predicate
from app.conversation_runs import committed
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.jobs import wake
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.user import User
from app.services import trace_storage
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.sqlite_test_engine import engine


async def _allowed(_db: AsyncSession) -> None:
    return None


async def _running(db: AsyncSession) -> tuple[Conversation, uuid.UUID]:
    conversation = await seed_conversation(db)
    run_id = uuid.uuid4()
    db.add(
        ConversationRun(
            id=run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            source="chat",
            status="running",
            is_active=True,
        )
    )
    await db.commit()
    return conversation, run_id


def _target(
    conversation: Conversation, run_id: uuid.UUID, authorize: Any = _allowed
) -> committed.CommittedRun:
    return committed.CommittedRun(conversation.id, run_id, str(run_id), TestSession, authorize)


def _event(run_id: uuid.UUID, index: int) -> dict[str, Any]:
    return {"id": f"{run_id}-{index}", "event": "content_delta", "data": {"delta": str(index)}}


async def _commit(
    db: AsyncSession, conversation: Conversation, run_id: uuid.UUID, *index: int
) -> None:
    await trace_storage.append_events(
        db,
        conversation_id=conversation.id,
        assistant_msg_id=str(run_id),
        events_chunk=[_event(run_id, i) for i in index],
    )
    await db.commit()


async def _end_run(
    db: AsyncSession,
    conversation: Conversation,
    run_id: uuid.UUID,
    *last: int,
    status: str = "completed",
) -> None:
    """The run's own last transaction: its closing events and the run row together."""
    if last:
        await trace_storage.append_events(
            db,
            conversation_id=conversation.id,
            assistant_msg_id=str(run_id),
            events_chunk=[_event(run_id, i) for i in last],
        )
    run = await db.get(ConversationRun, run_id)
    assert run is not None
    run.is_active, run.status = False, status
    await wake.announce(db, run_id)
    await db.commit()


async def _finalize(db: AsyncSession, conversation: Conversation, run_id: uuid.UUID) -> None:
    """A chat run's normal end: the trace is finalized, then the run ends."""
    await trace_storage.finalize_turn(db, assistant_msg_id=str(run_id))
    await db.commit()
    await asyncio.sleep(0.02)
    await _end_run(db, conversation, run_id)


class _Reader:
    """Collects what a follower yields; ``next`` waits for one more event."""

    def __init__(self, target: committed.CommittedRun, after_id: str | None = None) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.task = asyncio.create_task(self._read(target, after_id))

    async def _read(self, target: committed.CommittedRun, after_id: str | None) -> None:
        async for event in committed.follow(target, after_id=after_id):
            self.queue.put_nowait(event["id"].rsplit("-", 1)[1])

    async def next(self, count: int = 1) -> list[str]:
        got = [await asyncio.wait_for(self.queue.get(), 5) for _ in range(count)]
        await asyncio.sleep(0.02)  # the reader is asleep again before the writer goes on
        return got


@pytest.fixture(autouse=True)
def _timers(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only a commit's wake moves these tests on, unless a test shortens the timer.
    monkeypatch.setattr(committed, "_UNHEARD_SECONDS", 30.0)


async def test_stored_events_are_replayed_then_followed_until_the_turn_ends(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1, 2)
    reader = _Reader(_target(conversation, run_id))

    assert await reader.next(2) == ["1", "2"]
    await _commit(db, conversation, run_id, 3)
    assert await reader.next() == ["3"]
    await _commit(db, conversation, run_id, 3, 4)  # a retried flush stores nothing twice
    assert await reader.next() == ["4"]
    await _finalize(db, conversation, run_id)

    await asyncio.wait_for(reader.task, 5)
    assert reader.queue.empty()


async def test_a_reattachment_skips_what_the_reader_already_has(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1, 2, 3)
    reader = _Reader(_target(conversation, run_id), after_id=f"{run_id}-2")

    assert await reader.next() == ["3"]
    await _commit(db, conversation, run_id, 4)
    assert await reader.next() == ["4"]
    await _finalize(db, conversation, run_id)
    await asyncio.wait_for(reader.task, 5)


async def test_a_live_cursor_ahead_of_storage_waits_through_earlier_batches(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _running(db)
    reader = _Reader(_target(conversation, run_id), after_id=f"{run_id}-3")
    await asyncio.sleep(0.05)
    await _commit(db, conversation, run_id, 1, 2)
    await asyncio.sleep(0.05)
    await _commit(db, conversation, run_id, 3, 4, 5)
    assert await reader.next(2) == ["4", "5"]
    await _finalize(db, conversation, run_id)
    await asyncio.wait_for(reader.task, 5)
    assert reader.queue.empty()


async def test_an_unknown_cursor_replays_nothing_but_still_follows(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_target(conversation, run_id), after_id="not-an-event")
    await asyncio.sleep(0.05)
    assert reader.queue.empty()

    await _commit(db, conversation, run_id, 2)

    assert await reader.next() == ["2"]
    await _finalize(db, conversation, run_id)
    await asyncio.wait_for(reader.task, 5)


async def test_the_closing_event_stored_after_the_turn_was_finalized_is_delivered(
    db: AsyncSession,
) -> None:
    """A chat run finalizes its trace first and stores its closing event with its end."""
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1, 2)
    reader = _Reader(_target(conversation, run_id))
    assert await reader.next(2) == ["1", "2"]

    await trace_storage.finalize_turn(db, assistant_msg_id=str(run_id))
    await db.commit()  # wakes the reader: the run is still active, the stream goes on
    await asyncio.sleep(0.05)
    assert not reader.task.done()
    await _end_run(db, conversation, run_id, 3)

    assert await reader.next() == ["3"]
    await asyncio.wait_for(reader.task, 5)


async def test_a_run_that_ends_before_its_trace_is_finalized_ends_the_stream(
    db: AsyncSession,
) -> None:
    """An interrupted run stores its closing event and ends; the trace follows later."""
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_target(conversation, run_id))
    assert await reader.next() == ["1"]

    await _end_run(db, conversation, run_id, 2, status="interrupted")

    assert await reader.next() == ["2"]
    await asyncio.wait_for(reader.task, 5)  # not lost: the trace is still "streaming"


async def test_a_stale_run_is_reported_lost_after_what_it_stored(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_target(conversation, run_id))
    assert await reader.next() == ["1"]

    # The sweep closes the run and its trace after the worker died.
    await trace_storage.finalize_turn(db, assistant_msg_id=str(run_id), status="failed")
    await _end_run(db, conversation, run_id, status="stale")

    with pytest.raises(committed.RunLost):
        await asyncio.wait_for(reader.task, 5)


async def test_a_run_that_never_stored_anything_is_reported_lost(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    reader = _Reader(_target(conversation, run_id))
    await asyncio.sleep(0.05)

    await _end_run(db, conversation, run_id, status="failed")

    with pytest.raises(committed.RunLost):
        await asyncio.wait_for(reader.task, 5)


def _closing(conversation: Conversation, run_id: uuid.UUID) -> committed.CommittedRun:
    """A writer that ends its run first and stores its closing event afterwards."""
    return committed.CommittedRun(
        conversation.id, run_id, str(run_id), TestSession, _allowed, end_events={"closed"}
    )


async def _close(db: AsyncSession, conversation: Conversation, run_id: uuid.UUID) -> None:
    await trace_storage.append_events(
        db,
        conversation_id=conversation.id,
        assistant_msg_id=str(run_id),
        events_chunk=[{"id": f"{run_id}-9", "event": "closed", "data": {}}],
    )
    await db.commit()


async def test_a_writer_that_closes_after_its_run_ended_is_followed_to_its_closing_event(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_closing(conversation, run_id))
    assert await reader.next() == ["1"]

    await _end_run(db, conversation, run_id)  # the run ends; frames are still buffered
    await asyncio.sleep(0.05)
    assert not reader.task.done()
    await _commit(db, conversation, run_id, 2)
    assert await reader.next() == ["2"]
    await _close(db, conversation, run_id)

    assert await reader.next() == ["9"]
    await asyncio.wait_for(reader.task, 5)


async def test_a_writer_that_never_closes_is_reported_lost(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(committed, "_CLOSING_SECONDS", 0.2)
    conversation, run_id = await _running(db)
    reader = _Reader(_closing(conversation, run_id))
    await asyncio.sleep(0.05)

    await _end_run(db, conversation, run_id)

    with pytest.raises(committed.RunLost):
        await asyncio.wait_for(reader.task, 5)


async def test_a_stale_writer_is_reported_lost_at_once_even_with_a_finalized_trace(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_closing(conversation, run_id))
    assert await reader.next() == ["1"]

    await trace_storage.finalize_turn(db, assistant_msg_id=str(run_id), status="failed")
    await _end_run(db, conversation, run_id, status="stale")

    with pytest.raises(committed.RunLost):
        await asyncio.wait_for(reader.task, 2)  # well inside the closing wait


async def test_a_wake_that_never_arrives_only_costs_the_timer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation, run_id = await _running(db)

    async def lost(_db: AsyncSession, _key: object) -> None:
        return None

    monkeypatch.setattr(wake, "announce", lost)
    monkeypatch.setattr(committed, "_UNHEARD_SECONDS", 0.4)
    reader = _Reader(_target(conversation, run_id))
    await asyncio.sleep(0.5)  # the reader read twice and sleeps on its timer again

    await _commit(db, conversation, run_id, 1)
    await _finalize(db, conversation, run_id)

    assert await reader.next() == ["1"]
    await asyncio.wait_for(reader.task, 5)


async def test_a_reader_whose_access_was_revoked_gets_nothing_more(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    allowed = True

    async def authorize(_db: AsyncSession) -> None:
        if not allowed:
            raise AppError("conversation_not_found", "not found", status=404)

    reader = _Reader(_target(conversation, run_id, authorize))
    assert await reader.next() == ["1"]
    allowed = False

    await _commit(db, conversation, run_id, 2)

    await asyncio.wait_for(reader.task, 5)  # ended without an error and without event 2
    assert reader.queue.empty()


async def _member_running(db: AsyncSession) -> tuple[Conversation, uuid.UUID]:
    """A running run of a reader with a real account and membership graph."""
    conversation, run_id = await _running(db)
    await ensure_unit_scope(db, CurrentUser(id=TEST_USER_ID, email="m@test.dev", name="M"))
    await db.commit()
    return conversation, run_id


async def test_a_grant_is_read_with_the_events_and_the_full_check_is_not_asked(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _member_running(db)
    await _commit(db, conversation, run_id, 1)
    asked = 0

    async def authorize(_db: AsyncSession) -> None:
        nonlocal asked
        asked += 1
        raise AppError("conversation_not_found", "not found", status=404)

    grant = conversation_read_predicate(conversation.id, unit_context(TEST_USER_ID))
    reader = _Reader(replace(_target(conversation, run_id, authorize), grant=grant))

    assert await reader.next() == ["1"]
    await _commit(db, conversation, run_id, 2)
    assert await reader.next() == ["2"]
    assert asked == 0

    # The reader's account is closed in the transaction that stores the next event.
    owner = await db.get(User, TEST_USER_ID)
    assert owner is not None
    owner.is_active = False
    await _commit(db, conversation, run_id, 3)

    await asyncio.wait_for(reader.task, 5)  # ended without event 3
    assert reader.queue.empty()
    assert asked == 1  # the predicate no longer held, and the full check refused too


async def test_a_reader_the_grant_does_not_cover_is_decided_by_the_full_check(
    db: AsyncSession,
) -> None:
    """A predicate may be narrower than the full check (a background child, for one)."""
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    asked = 0

    async def authorize(_db: AsyncSession) -> None:
        nonlocal asked
        asked += 1

    reader = _Reader(replace(_target(conversation, run_id, authorize), grant=literal(False)))

    assert await reader.next() == ["1"]
    await _commit(db, conversation, run_id, 2)
    assert await reader.next() == ["2"]
    assert asked == 2
    await _finalize(db, conversation, run_id)
    await asyncio.wait_for(reader.task, 5)


async def test_a_granted_read_is_one_statement(db: AsyncSession) -> None:
    conversation, run_id = await _member_running(db)
    await _commit(db, conversation, run_id, 1)
    grant = conversation_read_predicate(conversation.id, unit_context(TEST_USER_ID))

    async def never(_db: AsyncSession) -> None:
        raise AssertionError("the grant held: the full check is not asked")

    target = replace(_target(conversation, run_id, never), grant=grant)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    sa_event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        reader = _Reader(target)
        assert await reader.next() == ["1"]
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", record)
    reader.task.cancel()

    assert len(statements) == 1, statements
