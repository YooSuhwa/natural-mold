"""Two requests that create the same memory settings at once must both be saved."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.agent import Agent
from app.models.memory import AgentMemorySettings, MemoryRecord, UserMemorySettings
from app.schemas.memory import AgentMemorySettingsUpdate, UserMemorySettingsUpdate
from app.services import agent_memo_service, memory_service, memory_writes
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_run_delete_races import (
    SeededGraph,
    _backend_pid,
    _wait_for_lock,
)
from tests.integration.test_conversation_run_delete_races import graph as graph
from tests.integration.test_conversation_run_delete_races import pg_factory as pg_factory

type Request = Callable[[AsyncSession, SeededGraph], Coroutine[Any, Any, None]]


async def _narrow_policy(db: AsyncSession, graph: SeededGraph) -> None:
    saved = await memory_service.update_agent_settings(
        db,
        graph.agent_id,
        unit_context(graph.user_id),
        AgentMemorySettingsUpdate(memory_policy_override="off"),
    )
    assert saved is not None and saved.memory_policy_override == "off"


async def _narrow_scopes(db: AsyncSession, graph: SeededGraph) -> None:
    saved = await memory_service.update_agent_settings(
        db,
        graph.agent_id,
        unit_context(graph.user_id),
        AgentMemorySettingsUpdate(memory_scopes_override="agent_only"),
    )
    assert saved is not None and saved.memory_scopes_override == "agent_only"


async def _open_memo(db: AsyncSession, graph: SeededGraph) -> None:
    _, enabled = await agent_memo_service.update_memo(
        db,
        actor=unit_context(graph.user_id),
        agent=await db.get_one(Agent, graph.agent_id),
        content=None,
        enabled=True,
    )
    assert enabled


async def _stop_reading(db: AsyncSession, graph: SeededGraph) -> None:
    saved = await memory_service.update_user_settings(
        db, unit_context(graph.user_id), UserMemorySettingsUpdate(memory_read_enabled=False)
    )
    assert saved.memory_read_enabled is False


async def _agent_scope_only(db: AsyncSession, graph: SeededGraph) -> None:
    saved = await memory_service.update_user_settings(
        db, unit_context(graph.user_id), UserMemorySettingsUpdate(allowed_scopes="agent")
    )
    assert saved.allowed_scopes == "agent"


async def _remember(db: AsyncSession, graph: SeededGraph, content: str) -> None:
    result = await memory_writes.write_memory(
        db,
        context=unit_context(graph.user_id),
        write=memory_writes.MemoryWrite(
            scope="user",
            content=content,
            shape=memory_service.MemoryShape(origin="user_stated"),
        ),
    )
    assert result.kind == "saved"


async def _remember_length(db: AsyncSession, graph: SeededGraph) -> None:
    await _remember(db, graph, "보고서는 짧게 쓴다")


async def _remember_tone(db: AsyncSession, graph: SeededGraph) -> None:
    await _remember(db, graph, "메일은 존댓말로 쓴다")


async def _overlap(
    pg_factory: async_sessionmaker[AsyncSession],
    graph: SeededGraph,
    monkeypatch: pytest.MonkeyPatch,
    first: Request,
    second: Request,
) -> None:
    """The second request reaches the row while the first one has not committed it yet."""
    async with pg_factory() as winner, pg_factory() as loser, pg_factory() as observer:
        written, release = anyio.Event(), anyio.Event()
        commit = winner.commit

        async def held_commit() -> None:
            await winner.flush()
            written.set()
            await release.wait()
            await commit()

        monkeypatch.setattr(winner, "commit", held_commit)
        loser_pid = await _backend_pid(loser)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(first, winner, graph)
            with anyio.fail_after(30):
                await written.wait()
            tasks.start_soon(second, loser, graph)
            await _wait_for_lock(observer, loser_pid)
            release.set()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(_narrow_scopes, _narrow_policy, id="scopes-then-policy"),
        pytest.param(_narrow_policy, _narrow_scopes, id="policy-then-scopes"),
        pytest.param(_open_memo, _narrow_policy, id="memo-then-policy"),
        pytest.param(_open_memo, _narrow_scopes, id="memo-then-scopes"),
        pytest.param(_narrow_policy, _open_memo, id="policy-then-memo"),
        pytest.param(_open_memo, _open_memo, id="memo-twice"),
    ],
)
async def test_both_changes_to_new_agent_settings_are_saved(
    pg_factory: async_sessionmaker[AsyncSession],
    graph: SeededGraph,
    monkeypatch: pytest.MonkeyPatch,
    first: Request,
    second: Request,
) -> None:
    await _overlap(pg_factory, graph, monkeypatch, first, second)
    async with pg_factory() as db:
        saved = await db.get_one(AgentMemorySettings, graph.agent_id)
    applied = {first, second}
    assert saved.memory_policy_override == ("off" if _narrow_policy in applied else "inherit")
    assert saved.memory_scopes_override == (
        "agent_only" if _narrow_scopes in applied else "inherit"
    )
    assert saved.shared_memo_enabled is (_open_memo in applied)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(_stop_reading, _agent_scope_only, id="two-changes"),
        pytest.param(_stop_reading, _remember_length, id="change-then-write"),
        pytest.param(_remember_length, _stop_reading, id="write-then-change"),
        pytest.param(_remember_length, _remember_tone, id="two-writes"),
    ],
)
async def test_new_user_settings_do_not_fail_the_other_request(
    pg_factory: async_sessionmaker[AsyncSession],
    graph: SeededGraph,
    monkeypatch: pytest.MonkeyPatch,
    first: Request,
    second: Request,
) -> None:
    await _overlap(pg_factory, graph, monkeypatch, first, second)
    async with pg_factory() as db:
        saved = await db.get_one(UserMemorySettings, graph.user_id)
        written = (
            await db.execute(
                MemoryRecord.__table__.select().where(MemoryRecord.user_id == graph.user_id)
            )
        ).all()
    applied = {first, second}
    assert saved.memory_read_enabled is (_stop_reading not in applied)
    assert saved.allowed_scopes == ("agent" if _agent_scope_only in applied else "both")
    assert len(written) == len(applied & {_remember_length, _remember_tone})
