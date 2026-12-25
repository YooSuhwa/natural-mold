"""Two builder deliveries share one PostgreSQL confirmation."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.builder_v3.nodes import phase8_build
from app.agent_runtime.builder_v3.state import BuilderState
from app.authz.resource_lifecycle import LifecycleChange
from app.authz.service_types import AuthzMode
from app.models.agent import AGENT_RUNTIME_PROFILE_BUILDER, Agent
from app.models.conversation import AGENT_BUILDER_SOURCE, Conversation
from app.schemas.builder import BuilderStatus
from app.services import builder_agent_finalization, builder_session_service
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat, active_chat

__all__ = ["active_chat"]


async def test_two_tabs_open_one_builder_conversation(active_chat: ActiveChat) -> None:
    request = {"user_request": "A private builder", "client_request_id": str(uuid4())}
    async with asyncio.timeout(30):
        first, second = await asyncio.gather(
            active_chat.client.post("/api/builder", json=request),
            active_chat.client.post("/api/builder", json=request),
        )
        assert first.status_code == second.status_code == 201, (first.text, second.text)
        session_id = first.json()["id"]
        assert second.json()["id"] == session_id
        assert first.json()["conversation_id"] is second.json()["conversation_id"] is None
        url = f"/api/builder/{session_id}/conversation"
        left, right = await asyncio.gather(active_chat.client.put(url), active_chat.client.put(url))
        assert left.status_code == right.status_code == 200, (left.text, right.text)
        assert left.json()["conversation_id"] == right.json()["conversation_id"] == session_id
        assert left.json()["conversation_agent_id"] == right.json()["conversation_agent_id"]
    async with active_chat.sessions() as db:
        assert [
            str(item)
            for item in await db.scalars(
                select(Conversation.id).where(
                    Conversation.user_id == active_chat.user_id,
                    Conversation.source == AGENT_BUILDER_SOURCE,
                )
            )
        ] == [session_id]
        assert [
            str(item)
            for item in await db.scalars(
                select(Agent.id).where(
                    Agent.user_id == active_chat.user_id,
                    Agent.runtime_profile == AGENT_RUNTIME_PROFILE_BUILDER,
                )
            )
        ] == [left.json()["conversation_agent_id"]]


async def test_second_graph_delivery_waits_and_returns_the_same_agent(
    active_chat: ActiveChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = unit_context(active_chat.user_id)
    name = f"Builder race {uuid4()}"
    async with active_chat.sessions() as db:
        session = await builder_session_service.create_session(db, context, name)
        session.status = BuilderStatus.PREVIEW
        session.draft_config = {"name": name}
        session_id = session.id
        await db.commit()

    checkpoint: BuilderState = {
        "session_id": str(session_id),
        "user_id": str(context.user_id),
        "org_id": str(context.org_id),
        "tenant_id": str(context.tenant_id),
    }
    monkeypatch.setattr(phase8_build, "async_session_factory", active_chat.sessions)
    graph_persisting = asyncio.Event()
    release_graph = asyncio.Event()
    holder_pid: int | None = None
    project = builder_agent_finalization.on_resource_created

    async def pause_before_commit(
        db: AsyncSession, agent: Agent, *, mode: AuthzMode | None = None
    ) -> LifecycleChange:
        nonlocal holder_pid
        holder_pid = await db.scalar(text("SELECT pg_backend_pid()"))
        graph_persisting.set()
        await release_graph.wait()
        return await project(db, agent, mode=mode)

    monkeypatch.setattr(builder_agent_finalization, "on_resource_created", pause_before_commit)
    async with asyncio.timeout(30), asyncio.TaskGroup() as tasks:
        graph = tasks.create_task(phase8_build._confirm_and_create_agent(checkpoint))
        await graph_persisting.wait()
        second = tasks.create_task(phase8_build._confirm_and_create_agent(checkpoint))
        async with active_chat.sessions() as observer:
            while not await observer.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE NOT granted AND :holder = ANY(pg_blocking_pids(pid)))"
                ),
                {"holder": holder_pid},
            ):
                assert not second.done()
                await asyncio.sleep(0.02)
        release_graph.set()

    agent_id, error = graph.result()
    assert error is None and agent_id is not None
    assert second.result() == (agent_id, None)
    async with active_chat.sessions() as db:
        assert [str(i) for i in await db.scalars(select(Agent.id).where(Agent.name == name))] == [
            agent_id
        ]
        confirmed = await builder_session_service.get_session(db, session_id, context)
        assert confirmed is not None and confirmed.status == BuilderStatus.COMPLETED
        assert str(confirmed.agent_id) == agent_id
