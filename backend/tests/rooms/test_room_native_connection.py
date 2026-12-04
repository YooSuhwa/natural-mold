"""A real expired personal connection suspends the Room graph before approval or egress."""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.types import INTERRUPT
from langgraph.types import Command, Interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_text import read_room_publication_policy
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.tenancy.checkpoint_audit import run_configurable
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_held_connection import REQUEST, _accept_news_run
from tests.rooms.test_room_native_connection_support import CLIENT_SECRET, NEWS, compile_news_graph
from tests.rooms.test_room_retry_versions import scene
from tests.test_conversation_gate_model import _RecordingModel

__all__ = ["scene"]
QUERY = "Room reports"
CALL_ID = "call_news_1"


async def _durable_slot(
    graph: Any, store: InMemorySaver, config: RunnableConfig, state: dict
) -> Interrupt:
    [slot] = state["__interrupt__"]
    assert (await graph.aget_state(config)).interrupts == (slot,)
    snapshot = await store.aget_tuple(config)
    assert snapshot is not None
    assert any(
        channel == INTERRUPT and list(value) == [slot]
        for _, channel, value in snapshot.pending_writes or []
    )
    return slot


def _respond(slot: Interrupt, decision: str) -> Command:
    answer = {"type": "respond", "message": decision, "attempt": slot.value["attempt"]}
    return Command(resume={slot.id: {"decisions": [answer]}})


@pytest.mark.parametrize("decision", ["unaudited_approve", "reject", "skip", "cancel"])
async def test_expired_private_connection_is_resumed_before_any_supplier_request(
    scene: DirectWork,
    db: AsyncSession,
    client: httpx.AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
) -> None:
    accepted, run_id, input_id, _, _, credential_id = await _accept_news_run(
        scene, client, test_app, monkeypatch
    )
    room = await room_context_for_run(db, run_id, input_id=input_id, actor=accepted.actor)
    fence = fence_for_run(await db.get_one(ConversationRun, run_id))
    credential = await db.get_one(Credential, credential_id)
    policy = await read_room_publication_policy(db, room.tenant_id)
    store = InMemorySaver()
    model = _RecordingModel(
        responses=[
            AIMessage("", tool_calls=[{"name": NEWS, "id": CALL_ID, "args": {"query": QUERY}}]),
            AIMessage("Finished"),
        ]
    )
    graph = await compile_news_graph(db, room, policy, model, store, monkeypatch)
    requests: list[httpx.Request] = []

    def supplier(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise AssertionError("The requester has not approved the external search")

    monkeypatch.setattr(
        "app.agent_runtime.room_news_connection.outbound_http_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(supplier)),
    )
    credential.status = "expired"
    await db.commit()
    config: RunnableConfig = {
        "configurable": run_configurable(str(room.conversation_id), run_id, room.tenant_id)
    }
    with run_fence_scope(fence):
        first = await graph.ainvoke({"messages": [HumanMessage(REQUEST)]}, config)
        slot = await _durable_slot(graph, store, config, first)
        assert slot.value["type"] == "auth_required" and slot.value["reason"] == "expired"
        assert slot.value["attempt"] == 1 and not requests
        [target] = slot.value["items"]
        assert target["fixable_by"] == "me" and target["tool_names"] == [NEWS]

        if decision in {"unaudited_approve", "reject"}:
            again = await graph.ainvoke(_respond(slot, "retry"), config)
            repeated = await _durable_slot(graph, store, config, again)
            assert repeated.value["attempt"] == 2
            assert repeated.value["auth_request_id"] == slot.value["auth_request_id"]
            assert repeated.id != slot.id and not requests

            credential.status = "active"
            await db.commit()
            ready = await graph.ainvoke(_respond(repeated, "retry"), config)
            approval = await _durable_slot(graph, store, config, ready)
            [action] = approval.value["action_requests"]
            assert action["name"] == NEWS and action["args"] == {"query": QUERY}
            assert not requests
            if decision == "unaudited_approve":
                with pytest.raises(GateRejected) as blocked:
                    await graph.ainvoke(
                        Command(resume={approval.id: {"decisions": [{"type": "approve"}]}}), config
                    )
                assert blocked.value.reason == GateReason.INVALID_ADMISSION and not requests
                return
            result = await graph.ainvoke(
                Command(resume={approval.id: {"decisions": [{"type": "reject"}]}}), config
            )
        else:
            result = await graph.ainvoke(_respond(slot, decision), config)
    assert not result.get("__interrupt__") and not requests
    [tool_result] = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert (tool_result.name, tool_result.tool_call_id, tool_result.status) == (
        NEWS,
        CALL_ID,
        "error",
    )
    assert len(model.seen) == (1 if decision == "cancel" else 2)
    if decision != "cancel":
        assert result["messages"][-1].content == "Finished"
    for value in [model.seen, *[checkpoint async for checkpoint in store.alist(config)]]:
        assert CLIENT_SECRET not in repr(value)
