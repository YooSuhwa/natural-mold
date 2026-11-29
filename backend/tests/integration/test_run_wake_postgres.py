"""Real asyncpg notification delivery, lost listener connections, and recovery."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import pytest
from asyncpg import Connection
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import database
from app.jobs import wake
from app.services import trace_storage
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

type Connections = tuple[async_sessionmaker[AsyncSession], AsyncEngine, str]

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(3):
        while not condition():  # noqa: ASYNC110 - observe the public listener state
            await asyncio.sleep(0.01)


@pytest.fixture
async def connections(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Connections]:
    writers, engine = _postgres_session_factory()
    application = f"wake-test-{uuid4().hex}"
    listener = create_async_engine(
        engine.url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.5,
        connect_args={"server_settings": {"application_name": application}},
    )
    monkeypatch.setattr(database, "engine", listener)
    monkeypatch.setattr(wake, "_RETRY_SECONDS", 0.5)
    try:
        yield writers, engine, application
    finally:
        await wake.close()
        await listener.dispose()
        await engine.dispose()


async def test_only_committed_savepoint_keys_reach_a_listener(connections: Connections) -> None:
    writers, _, _ = connections
    wake.start()
    await _until(wake.listening)
    key, discarded = uuid4(), uuid4()
    with wake.Waiter(key) as delivered, wake.Waiter(discarded) as rolled_back:
        async with writers() as db:
            savepoint = await db.begin_nested()
            await wake.announce(db, key)
            await wake.announce(db, discarded)
            await savepoint.rollback()
            async with db.begin_nested():
                await wake.announce(db, key)
            assert not await delivered.wait(0.1)
            await db.commit()
        assert await delivered.wait(2)
        assert not await rolled_back.wait(0.1)


async def test_killed_listener_releases_readers_and_reconnects(connections: Connections) -> None:
    writers, engine, application = connections
    wake.start()
    await _until(wake.listening)
    key = uuid4()
    with wake.Waiter(key) as waiting:
        async with engine.connect() as admin:
            assert await admin.scalar(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE application_name=:app"
                ),
                {"app": application},
            )
        assert await waiting.wait(3)
        assert not wake.listening()
        await _until(wake.listening)
        async with writers() as db:
            await wake.announce(db, key)
            await db.commit()
        assert await waiting.wait(2)


async def test_peer_keepalive_cannot_confirm_an_unanswered_probe(
    connections: Connections, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, engine, _ = connections
    sent = asyncio.Event()
    original_execute = Connection.execute

    async def lose_own_probe(conn: Connection, query: str, *args: Any, **kwargs: Any) -> str:
        if query == "SELECT pg_notify($1, $2)":
            sent.set()
            return "SELECT 1"
        return await original_execute(conn, query, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute", lose_own_probe)
    wake.start()
    await asyncio.wait_for(sent.wait(), 3)
    key = str(uuid4())
    with wake.Waiter(key) as waiting:
        async with engine.begin() as writer:
            for payload in (wake.KEEPALIVE, f"{wake.KEEPALIVE}:{uuid4().hex}", key):
                await writer.execute(
                    text("SELECT pg_notify(:channel, :value)"),
                    {"channel": wake.CHANNEL, "value": payload},
                )
        # Delivery of the final key proves the earlier peer probes reached this listener.
        assert await waiting.wait(2)
        assert not wake.listening()


async def test_listener_preserves_a_single_slot_request_pool(connections: Connections) -> None:
    wake.start()
    await _until(wake.listening)
    async with database.engine.connect() as request:
        assert await request.scalar(text("SELECT 1")) == 1


async def test_trace_notifies_only_for_committed_chunks(connections: Connections) -> None:
    writers, _, _ = connections
    _, _, conversation_id = await _seed_conversation(writers)
    trace_id = str(uuid4())
    wake.start()
    await _until(wake.listening)
    async with writers() as db:

        async def append(*ids: str) -> None:
            await trace_storage.append_events(
                db,
                conversation_id=conversation_id,
                assistant_msg_id=trace_id,
                events_chunk=[{"id": ident} for ident in ids],
            )

        with wake.Waiter(conversation_id) as frames:
            savepoint = await db.begin_nested()
            await append("discarded")
            await savepoint.rollback()
            await db.commit()

            await append("rolled-back")
            await db.rollback()

            async with db.begin_nested():
                await append("stored")
            assert not await frames.wait(0.1)
            await db.commit()
            assert await frames.wait(2)

            # A replay has no new chunk. The failed insertion has a valid last
            # ID, but its first ID exceeds the chunk column's size.
            await append("stored")
            await db.commit()
            with pytest.raises(DBAPIError):
                await append("x" * 256, "valid-tail")
            await db.rollback()
            # The listener processes the barrier after all previous commits.
            barrier = uuid4()
            with wake.Waiter(barrier) as caught_up:
                await wake.announce(db, barrier)
                await db.commit()
                assert await caught_up.wait(2)
            assert not await frames.wait(0.05)
