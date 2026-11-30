"""A reader follows durable output while the writer has an open PostgreSQL transaction."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import resolve_conversation_actor
from app.conversation_runs.committed import CommittedRun, follow
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent, MessageEventChunk
from app.services import trace_storage
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("separate_close", [False, True], ids=["legacy", "agent-api"])
async def test_reader_follows_commits_across_separate_connections(separate_close: bool) -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user_id, agent_id, conversation_id = await _seed_conversation(sessions)
        run_id = uuid4()
        reader_pids: set[int] = set()
        read_finished = asyncio.Event()

        @asynccontextmanager
        async def read_session() -> AsyncIterator[AsyncSession]:
            async with sessions() as db:
                yield db
            read_finished.set()

        async def authorize(db: AsyncSession) -> None:
            await resolve_conversation_actor(db, conversation_id, user_id)
            reader_pids.add((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())

        target = CommittedRun(
            conversation_id,
            run_id,
            str(run_id),
            read_session,
            authorize,
            end_events={"run_finished"} if separate_close else (),
        )
        events = [
            {"id": f"{run_id}-{i}", "event": name, "data": {}}
            for i, name in enumerate(("start", "content_delta", "run_finished"))
        ]

        async def append(db: AsyncSession, index: int) -> None:
            await trace_storage.append_events(
                db,
                conversation_id=conversation_id,
                assistant_msg_id=str(run_id),
                events_chunk=[events[index]],
            )

        async with sessions() as writer:
            run = ConversationRun(
                id=run_id,
                conversation_id=conversation_id,
                agent_id=agent_id,
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=user_id,
                source="chat",
                status="running",
                is_active=True,
            )
            writer.add(run)
            # Older turns keep a prefix on the parent row followed by ordinary chunks.
            writer.add(
                MessageEvent(
                    conversation_id=conversation_id,
                    assistant_msg_id=str(run_id),
                    events=[events[0]],
                    status="streaming",
                )
            )
            await writer.commit()
            await append(writer, 1)
            writer_pid = (await writer.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            # The open writer transaction pins its connection during this first read.
            async with aclosing(follow(target)) as first:
                assert (await anext(first))["id"] == events[0]["id"]
                assert reader_pids and writer_pid not in reader_pids
            # Reattach on another session, exactly after the first visible frame.
            async with aclosing(follow(target, after_id=events[0]["id"])) as resumed:

                async def read_frame_id() -> str:
                    return (await anext(resumed))["id"]

                read_finished.clear()
                async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                    pending = tasks.create_task(read_frame_id())
                    await read_finished.wait()
                    assert not pending.done()  # The reader saw only the acknowledged start.
                    await writer.commit()
                assert pending.result() == events[1]["id"]
                run.status, run.is_active = "completed", False
                if separate_close:
                    await writer.commit()
                    read_finished.clear()

                async def read_to_end() -> list[str]:
                    return [frame["id"] async for frame in resumed]

                async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                    tail = tasks.create_task(read_to_end())
                    if separate_close:
                        # The API writer has committed the run's end, but not its last frame.
                        await read_finished.wait()
                        assert not tail.done()
                    await append(writer, 2)
                    await writer.commit()
                assert tail.result() == [events[2]["id"]]
    finally:
        await engine.dispose()


async def test_concurrent_trace_writers_allocate_disjoint_ordinals_after_commit() -> None:
    sessions, engine = _postgres_session_factory()
    try:
        _, _, conversation_id = await _seed_conversation(sessions)
        trace_id = str(uuid4())
        async with sessions() as first, sessions() as second:
            first_pid = await first.scalar(text("select pg_backend_pid()"))
            second_pid = await second.scalar(text("select pg_backend_pid()"))

            async def append(db: AsyncSession, ident: str) -> None:
                await trace_storage.append_events(
                    db,
                    conversation_id=conversation_id,
                    assistant_msg_id=trace_id,
                    events_chunk=[{"id": ident}],
                    known_event_ids=set(),
                )

            await append(first, "a")
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                tasks.create_task(append(second, "b"))
                while first_pid not in await first.scalar(  # noqa: ASYNC110 - observe the database lock
                    text("select pg_blocking_pids(:pid)"), {"pid": second_pid}
                ):
                    await asyncio.sleep(0.01)
                await first.commit()
            await second.commit()
            rows = await second.execute(
                select(
                    MessageEventChunk.seq_start,
                    MessageEventChunk.seq_end,
                    MessageEventChunk.first_event_id,
                )
                .where(MessageEventChunk.assistant_msg_id == trace_id)
                .order_by(MessageEventChunk.seq_start)
            )
            assert rows.all() == [(1, 1, "a"), (2, 2, "b")]
    finally:
        await engine.dispose()
