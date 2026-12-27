"""Save an LLM connection while the real run worker streams an answer over a real socket."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import prepared_run_inputs
from app.agent_runtime.executor import execute_agent_stream_langgraph
from app.agent_runtime.lease_bound_model import LeaseSendGuard
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.mcp_tool import AgentMcpToolLink
from app.models.model import Model
from app.services import conversation_run_worker
from app.services.chat.transcript import read_transcript
from tests.authz import prepared_entry_testkit as ekit
from tests.conftest import TestSession


class ModelServer:
    """Send the first half of an answer, then wait until the test lets the rest go."""

    def __init__(self) -> None:
        self.half, self.rest = asyncio.Event(), asyncio.Event()
        self.requests = 0

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = next(
            int(line.split(b":")[1])
            for line in head.split(b"\r\n")
            if line.lower().startswith(b"content-length")
        )
        await reader.readexactly(length)
        self.requests += 1
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\r\n")
        try:
            await self._piece(writer, "앞부분 ", None)
            self.half.set()
            await self.rest.wait()
            await self._piece(writer, "뒷부분", None)
            await self._piece(writer, "", "stop")
            writer.write(b"data: [DONE]\n\n")
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    @staticmethod
    async def _piece(writer: asyncio.StreamWriter, text: str, finish: str | None) -> None:
        choice = {"index": 0, "delta": {"content": text}, "finish_reason": finish}
        chunk = {
            "id": "c",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "m",
            "choices": [choice],
        }
        writer.write(f"data: {json.dumps(chunk)}\n\n".encode())
        await writer.drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("lease", [False, True], ids=["ordinary", "lease"])
async def test_an_answer_survives_a_saved_connection(
    client: AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lease: bool,
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    prepare = _prepare_agents()
    harness = await ekit.setup(
        db,
        tmp_path,
        monkeypatch,
        [AIMessage("never")],
        provider="openai_compatible",
        with_child=False,
    )
    if not lease:
        for module, original in prepare.items():
            monkeypatch.setattr(module, "_prepare_agent", original)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", lease)
    upstream = ModelServer()
    server = await asyncio.start_server(upstream.answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    agent = await db.get_one(Agent, harness.seeded.graph.agent_id)
    model = await db.get_one(Model, agent.model_id)
    model.base_url = f"http://127.0.0.1:{port}/v1"
    await db.execute(delete(AgentMcpToolLink).where(AgentMcpToolLink.agent_id == agent.id))
    await db.commit()

    if lease:
        seams = prepared_run_inputs.materializer_seams()
        assert seams is not None

        def loopback_model(
            spec: LeaseModelSpec, guard: LeaseSendGuard
        ) -> prepared_run_inputs.OwnedModel:
            assert spec.base_url == f"http://127.0.0.1:{port}/v1"
            return prepared_run_inputs.default_model_factory(spec, guard)

        monkeypatch.setattr(
            prepared_run_inputs,
            "materializer_seams",
            lambda: replace(seams, model_factory=loopback_model),
        )

    run_id = harness.seeded.run_id
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=harness.seeded.request.conversation_id,
        cfg=await ekit.entry_cfg(harness),
        user=harness.seeded.user,
        input_payload={"messages": [{"role": "user", "content": "hi"}]},
        moldy_source="chat",
        executor_fn=execute_agent_stream_langgraph,
    )
    task = conversation_run_worker.get_run_task_registry().get(run_id)
    assert task is not None
    try:
        async with asyncio.timeout(60):
            first = asyncio.create_task(upstream.half.wait())
            await asyncio.wait({first, task}, return_when=asyncio.FIRST_COMPLETED)
            assert first.done(), await _state(run_id)
            saved = await client.post(
                "/api/credentials",
                json={
                    "definition_key": "openai",
                    "name": "다른 키",
                    "data": {"api_key": "sk-another"},
                },
            )
            assert saved.status_code == 201, saved.text
            upstream.rest.set()
            await task
    finally:
        upstream.rest.set()
        server.close()

    assert await _state(run_id) == ("completed", None)
    assert bool(harness.leases) is lease
    assert upstream.requests == 1
    conversation_id = harness.seeded.request.conversation_id
    assert conversation_id is not None
    async with TestSession() as session:
        history = await read_transcript(
            session,
            conversation_id=conversation_id,
            context=harness.seeded.graph.context,
            conv=await session.get_one(Conversation, conversation_id),
            user_id=harness.seeded.user.id,
            view="owner",
        )
    assert "앞부분 뒷부분" in history.model_dump_json(include={"messages"})


def _prepare_agents() -> dict:
    from app.agent_runtime import agent_stream_runner, langgraph_agent_stream_runner

    return {
        module: module._prepare_agent
        for module in (agent_stream_runner, langgraph_agent_stream_runner)
    }


async def _state(run_id) -> tuple[str, str | None]:
    async with TestSession() as db:
        row = (await db.scalars(select(ConversationRun).where(ConversationRun.id == run_id))).one()
        return row.status, row.error_code
