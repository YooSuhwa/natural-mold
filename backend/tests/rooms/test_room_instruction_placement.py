"""Continued Room work keeps every instruction in front of the question it was first sent with."""

from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime.root_context import RoomInstructionMiddleware
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input
from app.authz.runtime import get_authz
from app.conversation_gate.policy import read_room_publication_policy
from app.dependencies import CurrentUser
from app.models.conversation_run_input import ConversationRunInput
from app.services.conversation_agent_context import resolve_agent_context
from tests.anthropic_wire import AnthropicWire, direct_claude, text
from tests.authz.d04_support import allow
from tests.authz.lease_provider_wire import model_for
from tests.claude_requests import rewritten, texts
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.test_room_followup import Started, _complete, _start
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene

__all__ = ["scene"]

CITE = "Cite the collection period."
COUNT = "Count validated sources."


async def _instruct(scene: DirectWork, client: AsyncClient, version: int, words: str) -> None:
    fields = {"text": words, "expectedVersion": version - 1}
    assert "http" not in await _send(client, scene, "room_instructions", uuid4(), **fields)


async def _continue(scene: DirectWork, client: AsyncClient, work: Started, words: str) -> Started:
    await _complete(scene, work)
    fields = {"assignmentId": str(work.attempt_id), "text": words}
    receipt = await _send(client, scene, "room_followup", uuid4(), **fields)
    attempt = UUID(str(receipt["assignmentId"]))
    run, queued = await _start_first_run(scene, attempt)
    return Started(attempt, work.task_id, work.request_id, run, queued)


async def _run_config(scene: DirectWork, work: Started) -> tuple[AgentConfig, Any]:
    async with TestSession() as db:
        context = await room_context_for_input(
            db, work.input_id, actor=scene.actor, authz=scene.authz
        )
        user = CurrentUser(scene.actor.user_id, "tester@example.test", "Tester")
        cfg = await resolve_agent_context(
            db, context.conversation_id, user, context=context, include_subagents=False
        )
        cfg.conversation_gate = await read_room_publication_policy(db, scene.actor.tenant_id)
        queued = await db.get_one(ConversationRunInput, work.input_id)
        return cfg, {"messages": queued.input_payload["messages"]}


async def test_continued_work_keeps_each_instruction_where_it_was_first_told(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    may = allow(
        ("can_edit_room", f"room:{scene.room.id}"),
        ("can_use", f"llm_model:{scene.agents[0].model_id}"),
    )
    scene = replace(scene, authz=direct_work_authz(scene.room, scene.agents, extra=may))
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: scene.authz)
    await bind_request_authz(scene.authz)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        AsyncMock(return_value="test-only-key"),
    )
    saver = InMemorySaver()
    wire = AnthropicWire(*[[text(f"Answer {n}")] for n in range(3)])

    async def answer(work: Started) -> AgentConfig:
        cfg, question = await _run_config(scene, work)
        async with model_for(False, "anthropic", None, "claude-opus-5-6") as model:
            graph = create_agent(
                model,
                system_prompt="Draft helper",
                middleware=RoomInstructionMiddleware.for_config(cfg),
                checkpointer=saver,
            )
            await graph.ainvoke(
                question,
                {"configurable": {"thread_id": "room"}},
                durability="sync",
            )
        return cfg

    with direct_claude(monkeypatch, wire):
        await _instruct(scene, client, 1, CITE)
        work = await _start(scene, client)
        await answer(work)
        await _instruct(scene, client, 2, COUNT)
        work = await _continue(scene, client, work, "Add the second note")
        await answer(work)
        work = await _continue(scene, client, work, "Add the third note")
        await answer(work)

    assert not rewritten(wire.requests)
    said = texts(wire.requests[-1])
    assert [said.count(CITE), said.count(COUNT)] == [1, 1]
    assert said.index(CITE) == 0 and "first draft" in said[1]
    assert "second note" in said[said.index(COUNT) + 1]
    [row] = [row async for row in saver.alist({"configurable": {"thread_id": "room"}}, limit=1)]
    assert CITE not in str(row.checkpoint)
