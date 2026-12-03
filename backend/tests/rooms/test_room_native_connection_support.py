"""Compile the protected Room graph with an ordinary requester's registered news connection."""

from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.agent_runtime.room_call_guard import RoomCallGuard, room_candidate
from app.agent_runtime.room_text_surface import configure_room_text
from app.agent_runtime.runtime.connection_guard import with_connection_guard
from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_model_tools import allowed_room_tools
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.tool import Tool
from app.services.conversation_agent_context import resolve_agent_context
from tests.authz.f05_support import bind
from tests.conftest import TestSession
from tests.rooms.test_room_native_connection_scope import link_news_resource

CLIENT_ID = "room-fixture-client"
CLIENT_SECRET = "room-fixture-only-secret"
NEWS = "naver_search_news"


async def personal_news_credential(db: AsyncSession, actor: OrgContext) -> Credential:
    credential = await credential_service.create(
        db,
        CredentialCreation(
            "naver_search",
            "Personal news",
            {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
        ),
        actor,
    )
    await db.commit()
    return credential


async def seed_personal_news(
    db: AsyncSession, actor: OrgContext, agent: Agent
) -> tuple[Tool, Credential]:
    tool = await link_news_resource(db, actor, agent)
    credential = await personal_news_credential(db, actor)
    await bind(db, actor.user_id, "tool", tool.id, credential)
    return tool, credential


async def compile_news_graph(
    db: AsyncSession,
    room: RoomExecutionContext,
    policy: GatePolicy,
    model: BaseChatModel,
    store: InMemorySaver,
    monkeypatch: pytest.MonkeyPatch,
    *,
    recovering: bool = False,
) -> Any:
    from app.agent_runtime.room_news_connection import (
        configure_room_news,
        selected_room_news,
    )
    from app.services.room_run_news_selection import bind_configured_room_news

    # All nested, short-lived transactions use this test's database. The production
    # tenant checker, credential lookup, call authorization and interrupt stay in place.
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_policy.async_session", TestSession
    )
    user = CurrentUser(room.user_id, "requester@example.test", "Requester")
    cfg = await resolve_agent_context(
        db, room.conversation_id, user, context=room, room_text_policy=policy
    )
    configure_room_text(cfg)
    await configure_room_news(db, cfg)
    assert room.run_id is not None
    row = await db.get_one(ConversationRun, room.run_id, with_for_update=True)
    await bind_configured_room_news(
        db, row, room, selected_room_news(cfg.tools_config), recovering=recovering
    )
    await db.commit()
    toolset = prepared_tool_set(
        cfg.tools_config, create_tool=create_tool_for_runtime, allow_mcp=True, stored_policy=False
    )
    tools = allowed_room_tools(policy, room, toolset.tools)
    assert [tool.name for tool in tools] == [NEWS]
    saved = ProtectedCheckpointSaver(
        store, policy, thread_id=str(room.conversation_id), run_id=str(room.run_id)
    )
    guard = RoomCallGuard.for_config(cfg)
    assert guard is not None
    middleware = with_connection_guard([], cfg, tools, mode="interrupt")
    middleware.append(guard)
    interrupts = _build_interrupt_on_policy(
        cfg.middleware_configs, tools, include_ask_user=False, is_trigger_mode=False
    )
    with chat_model_build(policy, room=room):
        graph = build_agent(
            room_candidate(guard, cfg, model, index=0),
            tools,
            "Report the count.",
            middleware=middleware,
            interrupt_on=interrupts,
            checkpointer=saved,
        )
    saved.bind_graph(graph)
    return graph
