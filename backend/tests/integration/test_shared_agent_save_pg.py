"""The owner and an editor change one agent at the same time: the later change is refused."""

from __future__ import annotations

from uuid import UUID, uuid4

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.assistant.tools.write_tools import build_write_tools
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.models.agent import Agent
from app.schemas.agent import AgentUpdate
from app.services.agent_update_service import update_agent
from app.services.tenants.versioning import etag
from tests.authz.e01_support import add_member
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_run_delete_races import (
    SeededGraph,
    _backend_pid,
    _wait_for_lock,
)
from tests.integration.test_conversation_run_delete_races import graph as graph
from tests.integration.test_conversation_run_delete_races import pg_factory as pg_factory


@pytest.mark.parametrize("owner_first", [True, False], ids=["owner-first", "editor-first"])
async def test_the_later_of_two_saves_from_one_version_is_refused(
    pg_factory: async_sessionmaker[AsyncSession],
    graph: SeededGraph,
    monkeypatch: pytest.MonkeyPatch,
    owner_first: bool,
) -> None:
    editor = uuid4()
    async with pg_factory() as db:
        await add_member(db, editor)
        version = etag((await db.get_one(Agent, graph.agent_id)).updated_at)
    obj = f"agent:{graph.agent_id}"
    held = frozenset(
        (f"user:{user}", permission, obj)
        for user in (graph.user_id, editor)
        for permission in ("can_run", "can_view_config", "can_edit")
    )
    monkeypatch.setattr("app.authz.runtime._current", AuthzService(FakeAuthz(held), mode="enforce"))

    async def save(db: AsyncSession, user_id: UUID, name: str) -> None:
        await update_agent(
            db,
            await db.get_one(Agent, graph.agent_id),
            AgentUpdate(name=name),
            context=unit_context(user_id),
            expected_version=version,
            keep_unseen=True,
        )
        await db.commit()

    refused: list[str] = []

    async def save_late(db: AsyncSession, user_id: UUID) -> None:
        try:
            await save(db, user_id, "second")
        except AppError as error:
            await db.rollback()
            refused.append(error.code)

    first, second = (graph.user_id, editor) if owner_first else (editor, graph.user_id)
    async with pg_factory() as winner, pg_factory() as loser, pg_factory() as observer:
        loser_pid = await _backend_pid(loser)
        async with anyio.create_task_group() as tasks:
            commit = winner.commit

            async def commit_once_the_other_waits() -> None:
                tasks.start_soon(save_late, loser, second)
                await _wait_for_lock(observer, loser_pid)
                await commit()

            monkeypatch.setattr(winner, "commit", commit_once_the_other_waits)
            await save(winner, first, "first")
    async with pg_factory() as db:
        assert (await db.get_one(Agent, graph.agent_id)).name == "first"
    assert refused == ["stale_version"]


async def test_the_assistant_waits_for_the_owner_and_keeps_their_setting(
    pg_factory: async_sessionmaker[AsyncSession],
    graph: SeededGraph,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = uuid4()
    masks = {"type": "pii", "params": {"pii_type": "ip", "strategy": "mask"}}
    retry = {"type": "tool_retry", "params": {"max_retries": 2}}
    blocks = {**masks, "params": {**masks["params"], "strategy": "block"}}  # type: ignore[dict-item]
    async with pg_factory() as db:
        await add_member(db, editor)
        (await db.get_one(Agent, graph.agent_id)).middleware_configs = [masks, retry]
        await db.commit()
    obj = f"agent:{graph.agent_id}"
    held = frozenset(
        (f"user:{editor}", permission, obj)
        for permission in ("can_run", "can_view_config", "can_edit")
    )
    monkeypatch.setattr("app.authz.runtime._current", AuthzService(FakeAuthz(held), mode="enforce"))
    pids: list[int] = []
    connected = anyio.Event()

    def assistant_session(*args: object, **kwargs: object) -> AsyncSession:
        session = pg_factory()
        read = session.scalar

        async def note_pid(*query, **options):
            if not pids:
                pids.append(await _backend_pid(session))
                connected.set()
            return await read(*query, **options)

        session.scalar = note_pid  # type: ignore[method-assign]
        return session

    monkeypatch.setattr(
        "app.agent_runtime.assistant.tools.write_tools.tenant_sessions",
        lambda *args, **kwargs: assistant_session,
    )
    monkeypatch.setattr(
        "app.agent_runtime.assistant.tools.write_tools.org_writer_sessions", lambda made: made
    )
    async with pg_factory() as db:
        tools = build_write_tools(db, graph.agent_id, unit_context(editor))
    change = next(tool for tool in tools if tool.name == "update_middleware_config")
    answers: list[str] = []

    async def ask() -> None:
        answers.append(
            await change.ainvoke({"middleware_name": "tool_retry", "params": {"max_retries": 5}})
        )

    async with pg_factory() as owner, pg_factory() as observer:
        (await owner.get_one(Agent, graph.agent_id)).middleware_configs = [blocks, retry]
        await owner.flush()
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(ask)
            with anyio.fail_after(30):
                await connected.wait()
            await _wait_for_lock(observer, pids[0])
            await owner.commit()
    assert "다시 시도" in answers[0]
    async with pg_factory() as db:
        assert (await db.get_one(Agent, graph.agent_id)).middleware_configs == [blocks, retry]
