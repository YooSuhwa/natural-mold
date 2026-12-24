"""The checked graph advertises one server-owned question tool and resumes its exact call."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.interrupts import _build_interrupt_on_policy
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.model_middleware import _request, chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_model_tools import allowed_room_tools, room_history_tool_texts
from app.conversation_gate.room_question_checkpoint import room_question_bound
from app.conversation_gate.room_question_fields import checked_room_question_call
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation_run import ConversationRun
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_conversation_gate_model import _RecordingModel


class _QuestionModel(_RecordingModel):
    tool_names: list[list[str]] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> _QuestionModel:
        self.tool_names.append([t.name for t in tools])
        return self


@tool("ask_user")
def _impostor(question: str) -> str:
    """An unrelated tool that reused the trusted tool name."""
    raise AssertionError("An unregistered tool executed")


def test_room_tool_result_must_belong_to_the_preceding_offered_call() -> None:
    call = AIMessage(
        content="",
        tool_calls=[{"name": "ask_user", "args": {"question": "Which?"}, "id": "question_1"}],
    )
    answer = ToolMessage(content="A", name="ask_user", tool_call_id="question_1")
    assert room_history_tool_texts([call, answer], {"ask_user"}) == ["Which?"]
    for history in ([answer], [call], [call, answer.model_copy(update={"tool_call_id": "other"})]):
        with pytest.raises(GateRejected):
            room_history_tool_texts(history, {"ask_user"})


async def _authority(db: AsyncSession, *, controls: bool) -> RoomExecutionContext:
    rows = await seed_unit_room_execution(db)
    if controls:
        policy = GatePolicy(rows.actor.tenant_id, "off", surface="room_text")
        rows.run.metadata_json = {
            ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION,
            ADMISSION_METADATA_KEY: policy.to_snapshot(),
        }
    await db.commit()
    return await room_context_for_run(db, rows.run.id, actor=rows.actor)


@pytest.mark.parametrize("cuts", [0, 1, 2])
async def test_v5_deep_agent_passes_only_the_checked_question_and_returns_the_native_answer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, cuts: int
) -> None:
    room = await _authority(db, controls=True)
    assert room.control_version == ROOM_CONTROL_VERSION
    assert isinstance(room.run_id, UUID)
    for module in (
        "app.conversation_gate.room_model_materials",
        "app.conversation_gate.room_model_supplements",
    ):
        monkeypatch.setattr(f"{module}.tenant_session", lambda actor: TestSession())
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    store = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        store, policy, thread_id=str(room.conversation_id), run_id=str(room.run_id)
    )
    cut = AIMessage(
        content="One question",
        tool_calls=[{"name": "ask_user", "args": {"question": "Which"}, "id": "call_cut"}],
        response_metadata={"finish_reason": "length"},
    )
    model = _QuestionModel(
        responses=[
            *[cut] * cuts,
            AIMessage(
                content="One question",
                tool_calls=[
                    {
                        "name": "ask_user",
                        "args": {"question": "Which draft?"},
                        "id": "call_question",
                    }
                ],
            ),
            AIMessage(content="Ready"),
        ]
    )
    interrupts = _build_interrupt_on_policy(
        None, [room_ask_user], include_ask_user=True, is_trigger_mode=False
    )
    with chat_model_build(policy, room=room):
        graph = build_agent(
            model,
            [room_ask_user],
            "Draft helper",
            checkpointer=saver,
            interrupt_on=interrupts,
            middleware=[EmptyContentRetryMiddleware()],
        )
    saver.bind_graph(graph)
    graph = graph.bind(durability="sync")
    config: RunnableConfig = {
        "configurable": {"thread_id": str(room.conversation_id), "moldy_run_id": str(room.run_id)}
    }
    row = await db.get_one(ConversationRun, room.run_id, with_for_update=True)
    fence = claim_run_owner(row, "room-question-test")
    await db.commit()
    monkeypatch.setattr(
        "app.conversation_gate.model_middleware.tenant_session", lambda actor: TestSession()
    )
    with run_fence_scope(fence):
        question = {"messages": [HumanMessage("Prepare a draft")]}
        if cuts == 2:
            with pytest.raises(OutputLimitError):
                await graph.ainvoke(question, config)
            return
        first = await graph.ainvoke(question, config)
        [slot] = first["__interrupt__"]
        assert slot.value == {"type": "ask_user", "question": "Which draft?"}
        second = await graph.ainvoke(
            Command(
                resume={slot.id: {"decisions": [{"type": "respond", "message": "Brief draft"}]}}
            ),
            config,
        )
    assert second["messages"][-1].content == "Ready"
    assert model.tool_names and all(names == ["ask_user"] for names in model.tool_names)
    [answer] = [m for m in model.seen[-1] if isinstance(m, ToolMessage)]
    assert (answer.name, answer.tool_call_id, answer.content) == (
        "ask_user",
        "call_question",
        "Brief draft",
    )


@pytest.mark.parametrize("setting", [True, {"allowed_decisions": ["respond"]}])
async def test_room_agent_with_an_explicit_approval_cannot_expose_a_native_question(
    db: AsyncSession, setting: Any
) -> None:
    room = await _authority(db, controls=True)
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    saved = [{"type": "human_in_the_loop", "params": {"interrupt_on": {"ask_user": setting}}}]
    interrupts = _build_interrupt_on_policy(
        saved, [room_ask_user], include_ask_user=True, is_trigger_mode=False
    )
    assert interrupts and interrupts["ask_user"] == setting
    with chat_model_build(policy, room=room):
        graph = build_agent(
            _QuestionModel(responses=[AIMessage(content="Ready")]),
            [room_ask_user],
            "Draft helper",
            interrupt_on=interrupts,
        )
    assert not room_question_bound(graph)


async def test_tool_name_alone_and_old_worker_version_never_enable_questions(
    db: AsyncSession,
) -> None:
    room = await _authority(db, controls=False)
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    assert allowed_room_tools(policy, room, [room_ask_user]) == []
    assert allowed_room_tools(policy, None, [room_ask_user]) == []


async def test_question_instructions_only_reach_the_provider_with_an_offered_tool(
    db: AsyncSession,
) -> None:
    from app.agent_runtime.tools.room_question import room_ask_user_with_multiple_choices

    room = await _authority(db, controls=True)
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    request = ModelRequest(
        model=_QuestionModel(responses=[AIMessage(content="Ready")]),
        messages=[HumanMessage(content="Ask me first")],
        system_message=SystemMessage(content="Writer"),
        tools=[room_ask_user_with_multiple_choices],
    )
    history = await _request(policy, request, None, room)
    assert history.system_message and history.system_message.content == "Writer"
    prepared = await _request(policy, history, None, room, provider=True)
    assert prepared.system_message
    assert "call the `ask_user` tool" in prepared.system_message.content
    assert "explanations of omissions" in prepared.system_message.content
    assert "생략했다는 말이나 각주도 남기지 마세요" in prepared.system_message.content
    assert "지정한 줄 수" in prepared.system_message.content
    assert request.system_message and request.system_message.content == "Writer"
    assert prepared.messages == history.messages

    restricted = GatePolicy(room.tenant_id, "enforce", surface="room_text")
    for gate, context, incoming in (
        (policy, room, request.override(tools=[_impostor])),
        (policy, room, request.override(tools=[])),
        (policy, None, request),
        (restricted, room, request),
    ):
        denied = await _request(gate, incoming, None, context, provider=True)
        assert not denied.tools
        assert denied.system_message and denied.system_message.content == "Writer"


async def test_enforcement_and_unregistered_tool_objects_remain_closed(db: AsyncSession) -> None:
    room = await _authority(db, controls=True)
    tools: list[BaseTool] = [room_ask_user, _impostor]
    assert (
        allowed_room_tools(GatePolicy(room.tenant_id, "enforce", surface="room_text"), room, tools)
        == []
    )
    assert allowed_room_tools(
        GatePolicy(room.tenant_id, "off", surface="room_text"), room, tools
    ) == [room_ask_user]
    with pytest.raises(GateRejected):
        await checked_room_question_call(
            GatePolicy(room.tenant_id, "observe", surface="room_text"),
            {
                "name": "ask_user",
                "args": {"question": "Choose", "options": ["One"]},
                "id": "choice",
            },
            direction="egress",
        )
