"""Continued Room work keeps every instruction in front of the question it was first sent with."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_input
from app.authz.runtime import get_authz
from app.conversation_gate.room_instructions import _OPINION_BY_ROLE, earlier_instructions
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.room import RoomAgent
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services import conversation_run_worker
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_queue_launch import launch_claimed_input_here
from app.services.room_collaboration_recovery import advance_plan
from app.services.room_work import dispatch_room_assignment
from tests.anthropic_wire import THINKING, direct_claude, text
from tests.authz.d04_support import allow
from tests.authz.unit_scope_fixture import create_test_credential
from tests.claude_chat import ChatWire
from tests.claude_requests import misfit_thinking, rewritten, texts
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.test_room_manual_opinions import _request
from tests.rooms.test_room_retry_versions import _send, scene
from tests.sqlite_test_engine import engine
from tests.test_conversations_router import completed_local_run as completed_local_run

__all__ = ["scene"]

CITE = "Cite the collection period."
COUNT = "Count validated sources."


@dataclass
class RoomWork:
    """Room work on the real run path, answered by Claude's wire format."""

    client: AsyncClient
    scene: DirectWork
    wire: ChatWire
    versions: int = 0

    async def instruct(self, words: str, **more: object) -> None:
        fields = {"text": words, "expectedVersion": self.versions, **more}
        await self.send("room_instructions", **fields)
        self.versions += 1

    async def send(self, operation: str, **fields: object) -> dict[str, object]:
        receipt = await _send(self.client, self.scene, operation, uuid4(), **fields)
        assert "http" not in receipt, receipt
        return receipt

    async def ask(self, words: str, *, ends: str = "completed", **fields: object) -> UUID:
        agent = {"kind": "agent", "id": str(self.scene.agents[0].id)}
        receipt = await self.send("room_post", text=words, recipientIds=[agent], **fields)
        ids = receipt["assignmentIds"]
        assert isinstance(ids, list)
        return await self.run(UUID(str(ids[0])), ends=ends)

    async def ask_for_opinions(self) -> UUID:
        """Both agents give their opinion; the attempt of the first one."""
        post, chosen = await _request(self.client, self.scene)
        await self.send("room_assign", **chosen)
        request_id = UUID(str(post["requestId"]))
        async with TestSession() as db:
            for _ in self.scene.agents:
                await advance_plan(db, self.scene.actor, self.scene.room.id, request_id)
                await db.commit()
            attempts = {
                row.agent_id: row.id
                for row in await db.scalars(
                    select(RoomAssignment).where(RoomAssignment.request_id == request_id)
                )
            }
        first, second = (attempts[agent.id] for agent in self.scene.agents)
        await self.run(second)
        async with TestSession() as db:
            await advance_plan(db, self.scene.actor, self.scene.room.id, request_id)
            await db.commit()
        return await self.run(first)

    async def go_on(self, attempt_id: UUID, words: str) -> UUID:
        fields = {"assignmentId": str(attempt_id), "text": words}
        receipt = await self.send("room_followup", **fields)
        return await self.run(UUID(str(receipt["assignmentId"])))

    async def run(self, attempt_id: UUID, *, ends: str = "completed") -> UUID:
        async with TestSession() as db:
            delivery = await dispatch_room_assignment(db, attempt_id, authz=self.scene.authz)
            assert delivery.input_id
            await db.commit()
            context = await room_context_for_input(
                db, delivery.input_id, actor=self.scene.actor, authz=self.scene.authz
            )
            claim = await claim_next_input(
                db, conversation_id=context.conversation_id, context=context
            )
            assert claim
            await db.commit()
        await self.finish(delivery.input_id, claim.run.id, ends=ends)
        return attempt_id

    async def finish(self, input_id: UUID, run_id: UUID, *, ends: str = "completed") -> None:
        self.wire.script = self.wire.script or [[THINKING, text("답변")]]
        await launch_claimed_input_here(input_id)
        task = conversation_run_worker.get_run_task_registry().get(run_id)
        if task:
            await task
        async with TestSession() as db:
            run = await db.get_one(ConversationRun, run_id)
            assert run.status == ends, run.error_code

    async def set_role(self, role: str) -> None:
        async with TestSession() as db:
            seat = await db.scalar(
                select(RoomAgent).where(RoomAgent.agent_id == self.scene.agents[0].id)
            )
            assert seat
            seat.role = role
            await db.commit()


@contextmanager
def _queries() -> Iterator[list[str]]:
    """What this task sends to the database."""
    seen: list[str] = []
    mine = asyncio.current_task()

    def add(_connection: object, _cursor: object, statement: str, *_: object) -> None:
        if asyncio.current_task() is mine:
            seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", add)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", add)


@pytest.fixture
async def work(
    scene: DirectWork,
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
) -> AsyncIterator[RoomWork]:
    may = allow(
        ("can_edit_room", f"room:{scene.room.id}"),
        ("can_revoke", f"room:{scene.room.id}"),
        ("can_use", f"llm_model:{scene.agents[0].model_id}"),
    )
    scene = replace(scene, authz=direct_work_authz(scene.room, scene.agents, extra=may))
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: scene.authz)
    await bind_request_authz(scene.authz)
    for module in ("runtime_component_builder", "runtime_config"):
        monkeypatch.setattr(f"app.agent_runtime.{module}._DATA_DIR", tmp_path / "data")
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        resolve_llm_api_key_for_agent,
    )
    async with TestSession() as db:
        for model in await db.scalars(select(Model)):
            model.provider, model.model_name = "anthropic", "claude-opus-5-6"
        fields = CredentialCreation("anthropic", "Claude", {"api_key": "sk-ant-fixture"})
        key = await create_test_credential(db, fields, scene.actor)
        for agent in scene.agents:
            (await db.get_one(Agent, agent.id)).llm_credential_id = key.id
        await db.commit()
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        yield RoomWork(client, scene, wire)


async def test_continued_work_keeps_each_instruction_where_it_was_first_told(
    work: RoomWork,
) -> None:
    await work.instruct(CITE)
    attempt = await work.ask("Summarize the first draft")
    await work.instruct(COUNT)
    attempt = await work.go_on(attempt, "Add the second note")
    attempt = await work.go_on(attempt, "Add the third note")

    assert not rewritten(work.wire.requests) and not misfit_thinking(work.wire.requests)
    said = texts(work.wire.requests[-1])
    assert len(work.wire.requests) == 3
    assert [said.count(CITE), said.count(COUNT)] == [1, 1]
    assert said.index(CITE) == 0 and "first draft" in said[2]
    assert "second note" in said[said.index(COUNT) + 2]
    saver = checkpointer._checkpointer
    assert isinstance(saver, InMemorySaver)
    assert CITE not in str([row.checkpoint async for row in saver.alist(None)])


@pytest.mark.parametrize("told", ["now", "before roles were kept"])
async def test_an_opinion_keeps_the_role_it_was_asked_for(work: RoomWork, told: str) -> None:
    await work.instruct(CITE)
    await work.set_role("researcher")
    attempt = await work.ask_for_opinions()
    if told != "now":
        async with TestSession() as db:
            for command in await db.scalars(select(RoomWorkCommand)):
                command.snapshot = {k: v for k, v in command.snapshot.items() if k != "role"}
            await db.commit()
    await work.set_role("writer")
    await work.go_on(attempt, "Shorten your opinion")

    said = [texts(request)[0] for request in work.wire.requests[1:]]
    assert said[0] == f"{CITE}\n\n{_OPINION_BY_ROLE['researcher']}"
    assert (said[1] == said[0]) is (told == "now")
    assert CITE in texts(work.wire.requests[2])[2:]
    assert not misfit_thinking(work.wire.requests)


async def test_earlier_turns_are_read_at_once(
    work: RoomWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: dict[int, set[int]] = {}

    async def counted(db: AsyncSession, context: RoomExecutionContext) -> Any:
        with _queries() as queries:
            earlier = await earlier_instructions(db, context)
        read.setdefault(len(earlier), set()).add(len(queries))
        return earlier

    monkeypatch.setattr("app.services.conversation_agent_context.earlier_instructions", counted)
    await work.instruct(CITE)
    attempt = await work.ask("Summarize the first draft")
    for number in range(2, 6):
        await work.instruct(f"Rule {number}")
        attempt = await work.go_on(attempt, f"Add note {number}")

    assert set(read) == {0, 1, 2, 3, 4}
    assert read[1] == read[4], read
