"""A disconnected SSE client must return the polling connection to the pool."""

from unittest.mock import Mock
from uuid import uuid4

import anyio
import pytest
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
