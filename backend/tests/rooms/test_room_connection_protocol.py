"""Capture the native v3 journal from the guarded news graph through both private waits."""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.conversation_gate.room_text import read_room_publication_policy
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.services.conversation_stream_persistence import build_persist_callback
from app.tenancy.checkpoint_audit import run_configurable
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_held_connection import REQUEST, _accept_news_run
from tests.rooms.test_room_native_connection import _respond
from tests.rooms.test_room_native_connection_support import CLIENT_SECRET, NEWS, compile_news_graph
from tests.rooms.test_room_retry_versions import scene
from tests.test_conversation_gate_model import _RecordingModel

__all__ = ["scene"]


async def test_native_journal_keeps_requester_query_and_connection_out_of_both_waits(
    scene: DirectWork,
    db: AsyncSession,
    client: httpx.AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accepted, run, input_id, _, _, credential_id = await _accept_news_run(
        scene, client, test_app, monkeypatch
    )
    room = await room_context_for_run(db, run, input_id=input_id, actor=accepted.actor)
    fence = fence_for_run(await db.get_one(ConversationRun, run))
    credential = await db.get_one(Credential, credential_id)
    policy = await read_room_publication_policy(db, room.tenant_id)
    query = "Personal connection protocol query"
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    persist = build_persist_callback(room.conversation_id, str(run), tenant=accepted.actor)
    call = {"name": NEWS, "id": "journal-news", "args": {"query": query}}
    model = _RecordingModel(responses=[AIMessage("", tool_calls=[call]), AIMessage("Done")])
    graph = await compile_news_graph(db, room, policy, model, InMemorySaver(), monkeypatch)
    credential.status = "expired"
    await db.commit()
    config: RunnableConfig = {
        "configurable": run_configurable(str(room.conversation_id), run, room.tenant_id)
    }

    async def capture(value: dict | Command) -> list[dict[str, Any]]:
        trace = []
        errors = []
        wire = "".join(
            [
                part
                async for part in stream_agent_response_langgraph(
                    graph,
                    value,
                    dict(config),
                    run_id=str(run),
                    output_policy=policy,
                    room_controls_enabled=True,
                    trace_sink=trace,
                    persist_callback=persist,
                    error_sink=errors,
                )
            ]
        )
        assert not errors, errors
        for private in (query, str(credential_id), CLIENT_SECRET):
            assert private not in repr(trace) and private not in wire
        return [row["data"] for row in trace if row["method"] == "input.requested"]

    with run_fence_scope(fence):
        [waiting] = await capture({"messages": [HumanMessage(REQUEST)]})
        [connection] = (await graph.aget_state(config)).interrupts
        assert waiting == {
            "interrupt_id": connection.id,
            "namespace": [],
            "payload": {"type": "auth_required"},
        }
        assert connection.value["items"][0]["credential_id"] == str(credential_id)
        credential.status = "active"
        await db.commit()
        [review] = await capture(_respond(connection, "retry"))
        [approval] = (await graph.aget_state(config)).interrupts
        assert review == {
            "interrupt_id": approval.id,
            "namespace": [],
            "payload": {"type": "approval"},
        }
        assert approval.value["action_requests"][0]["args"] == {"query": query}
        assert not await capture(Command(resume={approval.id: {"decisions": [{"type": "reject"}]}}))
