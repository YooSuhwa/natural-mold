"""The production Room model middleware requests complete typed calls from a real chat client."""

import json
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.e2e_scripted_model import ASK_USER_VARIANTS, E2EScriptedChatModel
from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, LLMErrorKind, Route
from app.llm_gateway.gates import RoomPermit
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.lifetime import model_lifetime, register_model
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.llm_gateway.transports import direct
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_interrupts import interrupt_id_from_events
from tests.authz.lease_provider_wire import install_wire
from tests.conftest import TestSession
from tests.llm_gateway.fakes import Notes, no_wait
from tests.rooms.test_room_model_questions import _authority


@pytest.mark.parametrize(
    ("streaming", "retry", "private_binding"),
    [(False, False, False), (True, False, False), (True, True, False), (False, False, True)],
    ids=["default", "streaming-client", "retry-fallback", "private-tool-binding"],
)
async def test_room_tool_client_waits_for_complete_checked_arguments(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    streaming: bool,
    retry: bool,
    private_binding: bool,
) -> None:
    room = await _authority(db, controls=True)
    assert isinstance(room.run_id, UUID)
    for module in (
        "app.conversation_gate.model_middleware",
        "app.conversation_gate.room_model_materials",
        "app.conversation_gate.room_model_supplements",
    ):
        monkeypatch.setattr(f"{module}.tenant_session", lambda actor: TestSession())
    policy = GatePolicy(room.tenant_id, "off", surface="room_text", output_hold="complete")
    requests: list[dict[str, Any]] = []
    first_message, question, answer, final = (
        "Start",
        "Which document?",
        "The new document",
        "Final reply",
    )
    if private_binding:
        first_message = "E2E_ASK_USER_TEXT"
        variant = ASK_USER_VARIANTS[first_message]
        question, final = variant["args"]["question"], variant["final"]

    notes = Notes()
    admission = RoomCallGuard(room, Mock())
    verify = AsyncMock(spec=admission.verify)
    monkeypatch.setattr(admission, "verify", verify)
    model_ids = {"gpt-4o": uuid4(), "gpt-4o-mini": uuid4()}
    limits = Limits(per_route=1)

    def candidate(name: str) -> ChatOpenAI:
        spec = CallSpec(
            "chat", room.tenant_id, room.org_id, room.user_id, room.agent_id, room.run_id
        )
        route = Route("openai", name, "scripted", "https://provider.invalid/v1", model_ids[name])
        guard = GatewayGuard.of(
            spec,
            route,
            notes,
            limits=limits,
            sleep=no_wait,
            permit_opener=RoomPermit(admission, route.model_id),
        )
        model = admission.model(register_model(direct.chat_model(guard)), route.model_id)
        assert isinstance(model, ChatOpenAI)
        return model.model_copy(update={"streaming": streaming})

    def respond(request: httpx.Request, lib: ModuleType) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        assert len(notes.opened) == len(requests)
        assert verify.await_count == len(requests) and verify.await_args is not None
        permit = verify.await_args.kwargs
        assert permit["before_model"] and permit["model_id"] == model_ids[body["model"]]
        assert body.get("stream", False) is False
        assert body["parallel_tool_calls"] is False
        assert [entry["function"]["name"] for entry in body["tools"]] == ["ask_user"]
        if retry and len(requests) == 1:
            return lib.Response(503, json={"error": {"message": "provider unavailable"}})
        if len(requests) == (2 if retry else 1):
            result = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "call_qa",
                        "function": {
                            "name": "ask_user",
                            "arguments": json.dumps({"question": question}),
                        },
                    }
                ],
            }
            reason = "tool_calls"
        else:
            assert body["messages"][-1] == {
                "role": "tool",
                "tool_call_id": "call_qa",
                "content": answer,
            }
            result = {"role": "assistant", "content": "Final reply"}
            reason = "stop"
        return lib.Response(
            200,
            json={
                "id": f"chatcmpl-{len(requests)}",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{"index": 0, "message": result, "finish_reason": reason}],
            },
        )

    thread = str(room.conversation_id)
    run = str(room.run_id)
    config = {"configurable": {"thread_id": thread, "moldy_run_id": run}}
    saver = ProtectedCheckpointSaver(InMemorySaver(), policy, thread_id=thread, run_id=run)
    owner = claim_run_owner(await db.get_one(ConversationRun, room.run_id), "room-http")
    await db.commit()
    install_wire(monkeypatch).handler = respond
    async with model_lifetime():
        model = E2EScriptedChatModel() if private_binding else candidate("gpt-4o")
        middleware = (
            [RouteFallbackMiddleware(fallbacks=[candidate("gpt-4o-mini")], limits=limits)]
            if retry
            else []
        )
        with chat_model_build(policy, room=room):
            graph = build_agent(
                model, [room_ask_user], "Ask", checkpointer=saver, middleware=middleware
            )
        saver.bind_graph(graph)
        graph = graph.bind(durability="sync")

        async def run_stream(value: dict | Command) -> tuple[list[dict], str]:
            trace = []
            persisted = []
            errors = []

            async def persist(events: list[dict]) -> None:
                persisted.extend(events)

            with run_fence_scope(owner):
                wire = "".join(
                    [
                        chunk
                        async for chunk in stream_agent_response_langgraph(
                            graph,
                            value,
                            config,
                            run_id=run,
                            trace_sink=trace,
                            error_sink=errors,
                            persist_callback=persist,
                            output_policy=policy,
                            room_controls_enabled=True,
                        )
                    ]
                )
            if errors:
                raise errors[0].error
            for output in (wire, repr(trace), repr(persisted)):
                assert question not in output and answer not in output
            return trace, wire

        trace, _ = await run_stream({"messages": [HumanMessage(id="start", content=first_message)]})
        (slot,) = (await graph.aget_state(config)).interrupts
        assert interrupt_id_from_events(trace) == slot.id and slot.value["question"] == question
        resumed, wire = await run_stream(
            Command(resume={slot.id: {"decisions": [{"type": "respond", "message": answer}]}})
        )
        assert resumed[-1]["data"] == {"event": "completed"} and final in wire
        assert model.disable_streaming is False
        if isinstance(model, ChatOpenAI):
            assert model.streaming is streaming
    if private_binding:
        assert not requests
        return
    assert [body["model"] for body in requests] == (
        ["gpt-4o", "gpt-4o-mini", "gpt-4o"] if retry else ["gpt-4o", "gpt-4o"]
    )
    if retry:
        failure = notes.closed[0].failure
        assert failure and failure.kind is LLMErrorKind.SERVER and failure.status == 503
        assert [total for _, _, total in notes.opened] == [1, 2, 1]
    assert [outcome.state for outcome in notes.closed[-2:]] == ["success", "success"]
    for body in requests:
        system = body["messages"][0]
        assert system["role"] == "system"
        assert "Ask" in system["content"]
        assert system["content"].count("Plain text closes this assignment") == 1
        assert "call the `ask_user` tool" in system["content"]
        assert "option_list" not in system["content"]
        assert system["content"].count("No editorial notes") == 1
        assert "identifiers" in system["content"]
        assert "ask whether more help" in system["content"]
