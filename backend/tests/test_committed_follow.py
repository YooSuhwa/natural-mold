"""Following a run's committed events from another process, one step at a time.

The writer here commits only while the reader sleeps: the SQLite test database is one
shared connection.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_runs import committed
from app.exceptions import AppError
from app.jobs import wake
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services import trace_storage
from tests.authz.g03_support import seed_conversation
from tests.conftest import TEST_USER_ID, TestSession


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


async def _finalize(db: AsyncSession, run_id: uuid.UUID, *, active: bool = False) -> None:
    await trace_storage.finalize_turn(db, assistant_msg_id=str(run_id))
    run = await db.get(ConversationRun, run_id)
    assert run is not None
    run.is_active, run.status = active, "completed"
    await db.commit()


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
    monkeypatch.setattr(committed, "_SETTLE_SECONDS", 0.05)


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
    await _finalize(db, run_id)

    await asyncio.wait_for(reader.task, 5)
    assert reader.queue.empty()


async def test_a_reattachment_skips_what_the_reader_already_has(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1, 2, 3)
    reader = _Reader(_target(conversation, run_id), after_id=f"{run_id}-2")

    assert await reader.next() == ["3"]
    await _commit(db, conversation, run_id, 4)
    assert await reader.next() == ["4"]
    await _finalize(db, run_id)
    await asyncio.wait_for(reader.task, 5)


async def test_an_unknown_cursor_replays_nothing_but_still_follows(db: AsyncSession) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_target(conversation, run_id), after_id="not-an-event")
    await asyncio.sleep(0.05)
    assert reader.queue.empty()

    await _commit(db, conversation, run_id, 2)

    assert await reader.next() == ["2"]
    await _finalize(db, run_id)
    await asyncio.wait_for(reader.task, 5)


async def test_a_run_that_ended_without_finishing_its_turn_is_reported_lost(
    db: AsyncSession,
) -> None:
    conversation, run_id = await _running(db)
    await _commit(db, conversation, run_id, 1)
    reader = _Reader(_target(conversation, run_id))
    assert await reader.next() == ["1"]

    run = await db.get(ConversationRun, run_id)
    assert run is not None
    run.is_active, run.status = False, "stale"  # its worker died: the turn stays "streaming"
    await db.commit()
    await wake.announce(db, run_id)
    await db.commit()

    with pytest.raises(committed.RunLost):
        await asyncio.wait_for(reader.task, 5)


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
    await _finalize(db, run_id)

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
