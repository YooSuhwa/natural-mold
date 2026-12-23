"""A disconnected SSE client must return the polling connection to the pool."""

import asyncio
from unittest.mock import Mock
from uuid import uuid4

import anyio
import pytest
from fastapi import Request
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.database import ShieldedAsyncSession
from app.services import ag_ui_read, conversation_stream_service
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_queue_concurrency import _postgres_session_factory


@pytest.mark.integration
@pytest.mark.asyncio
async def test_disconnect_during_poll_releases_the_connection_before_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine = _postgres_session_factory()
    sessions = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
    monkeypatch.setattr(conversation_stream_service, "async_session", sessions)
    conversation_id = uuid4()
    reader = ag_ui_read._Reader(
        ag_ui_read.ReadRequest(
            Request({"type": "http"}), unit_context(uuid4()), conversation_id, "run"
        )
    )
    reader.target = Mock()
    reader.target.run.conversation_id = conversation_id
    reader.target.run.id = uuid4()
    reader.projection = Mock()
    completed = False
    pid = None
    disconnect = anyio.CancelScope()

    async def read_change(db: AsyncSession, *_: object) -> bool:
        nonlocal completed, pid
        pid = await db.scalar(select(func.pg_backend_pid()))
        disconnect.cancel()
        completed = await db.scalar(select(1)) == 1
        return True

    monkeypatch.setattr(ag_ui_read, "committed_run_changed", read_change)
    limit_read = ag_ui_read._limit_disconnected_read

    async def limit_read_later(scope: anyio.CancelScope, deadline: asyncio.Timeout) -> None:
        """Give the read 30 s after the disconnect: the usual 0.25 s end while the loop stalls."""

        def reschedule(when: float) -> None:
            now = asyncio.get_running_loop().time()
            deadline.reschedule(now + 120 * (when - now))

        await limit_read(scope, Mock(reschedule=reschedule))

    monkeypatch.setattr(ag_ui_read, "_limit_disconnected_read", limit_read_later)
    try:
        with disconnect:
            await reader.wait_for_change(1)
            pytest.fail("a disconnected reader must not deliver another frame")
        assert disconnect.cancelled_caught
        assert completed
        async with sessions() as db:
            assert await db.scalar(select(func.pg_backend_pid())) == pid
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_disconnect_during_session_check_does_not_send_or_discard_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.types import Message, Receive, Scope, Send

    from app.dependencies import CurrentUser
    from app.security import stream_session

    _, engine = _postgres_session_factory()
    sessions = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
    actor = CurrentUser(id=uuid4(), name="Reader", email="reader@example.com")
    disconnect = anyio.CancelScope()
    sent: list[str] = []
    pid = None

    async def validate(request: Request, current: CurrentUser) -> bool:
        nonlocal pid
        assert current == actor
        async with sessions() as db:
            pid = await db.scalar(select(func.pg_backend_pid()))
            disconnect.cancel()
            return await db.scalar(select(1)) == 1

    async def stream(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": b"data: private\n\n"})

    async def capture(message: Message) -> None:
        sent.append(message["type"])

    monkeypatch.setattr(stream_session, "stream_session_is_current", validate)
    monkeypatch.setattr(
        stream_session,
        "fail_after",
        lambda limit, **options: anyio.fail_after(15 * limit, **options),
    )
    try:
        with disconnect:
            await stream_session.StreamSessionMiddleware(stream)(
                {"type": "http", "state": {"current_user": actor}}, Mock(), capture
            )
        assert disconnect.cancelled_caught
        assert sent == ["http.response.start"]
        async with sessions() as db:
            assert await db.scalar(select(func.pg_backend_pid())) == pid
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_disconnected_readers_do_not_keep_slow_queries_checked_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine = _postgres_session_factory()
    sessions = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
    monkeypatch.setattr(conversation_stream_service, "async_session", sessions)
    ready = anyio.Event()
    pids: set[int] = set()
    completed: list[int] = []

    async def wait_for_sleepers(expected: int) -> None:
        async with sessions() as observer:
            while True:
                count = await observer.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE pid = ANY(:pids) AND wait_event = 'PgSleep'"
                    ),
                    {"pids": list(pids)},
                )
                await observer.rollback()
                if count == expected:
                    return
                await anyio.sleep(0.01)

    async def slow_read() -> None:
        reader = ag_ui_read._Reader(
            ag_ui_read.ReadRequest(Request({"type": "http"}), unit_context(uuid4()), uuid4(), "run")
        )
        async with reader._read_session() as db:
            pid = await db.scalar(select(func.pg_backend_pid()))
            assert pid is not None
            pids.add(pid)
            if len(pids) == 3:
                ready.set()
            await db.execute(select(func.pg_sleep(30)))
            completed.append(pid)

    try:
        async with anyio.create_task_group() as readers:
            for _ in range(3):
                readers.start_soon(slow_read)
            with anyio.fail_after(15):
                await ready.wait()
                await wait_for_sleepers(3)
            started = anyio.current_time()
            readers.cancel_scope.cancel()
        with anyio.fail_after(15):
            await wait_for_sleepers(0)
        assert anyio.current_time() - started < 15
        assert not completed
        assert isinstance(engine.pool, AsyncAdaptedQueuePool)
        assert engine.pool.checkedout() == 0
        connected = ag_ui_read._Reader(
            ag_ui_read.ReadRequest(Request({"type": "http"}), unit_context(uuid4()), uuid4(), "run")
        )
        async with connected._read_session() as db:
            await db.execute(select(func.pg_sleep(0.4)))
            assert await db.scalar(select(1)) == 1
    finally:
        await engine.dispose()
