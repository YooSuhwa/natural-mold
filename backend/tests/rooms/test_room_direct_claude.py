"""A Claude connected directly to Anthropic answers in a Room."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.models.conversation_run import ConversationRun
from tests.anthropic_wire import (
    REDACTED,
    SIGNATURE,
    THINKING,
    AnthropicWire,
    direct_claude,
    text,
    tool_use,
)
from tests.authz.lease_provider_wire import model_for
from tests.claude_requests import cache_marks
from tests.conftest import TestSession
from tests.rooms.test_room_model_questions import _authority

pytestmark = pytest.mark.filterwarnings(
    "ignore:The v3 streaming protocol on Pregel is experimental"
)


@pytest.mark.parametrize("leased", [False, True], ids=["chat", "leased"])
@pytest.mark.parametrize(
    "thoughts",
    [[], [THINKING], [THINKING, REDACTED]],
    ids=["plain", "thinking", "redacted-thinking"],
)
@pytest.mark.parametrize("asks", [True, False], ids=["asks-first", "answers"])
async def test_claude_answers_in_a_room(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, asks: bool, thoughts: list[Any], leased: bool
) -> None:
    """A Room without question tools streams the answer. One that asks gets it whole.

    A Room that checks every text offers no question tool.
    """
    room = await _authority(db, controls=asks)
    assert isinstance(room.run_id, UUID)
    for module in ("model_middleware", "room_model_materials", "room_model_supplements"):
        monkeypatch.setattr(
            f"app.conversation_gate.{module}.tenant_session", lambda actor: TestSession()
        )
    mode = "off" if asks else "enforce"
    policy = GatePolicy(room.tenant_id, mode, surface="room_text", output_hold="complete")
    thread, run = str(room.conversation_id), str(room.run_id)
    config = {"configurable": {"thread_id": thread, "moldy_run_id": run}}
    saver = ProtectedCheckpointSaver(InMemorySaver(), policy, thread_id=thread, run_id=run)
    owner = claim_run_owner(await db.get_one(ConversationRun, room.run_id), "room-claude")
    await db.commit()
    question = [*thoughts, tool_use("ask_user", {"question": "어느 문서인가요?"})]
    answer = [*thoughts, text("새 문서로 정리했습니다.")]
    wire = AnthropicWire(*([question, answer] if asks else [answer]))
    sent = ""
    saved: list[dict[str, Any]] = []

    with direct_claude(monkeypatch, wire):
        async with model_for(
            leased, "anthropic", "https://api.example.test", "claude-sonnet-5-5"
        ) as model:
            with chat_model_build(policy, room=room):
                graph = build_agent(
                    model, [room_ask_user] if asks else [], "Draft helper", checkpointer=saver
                )
            saver.bind_graph(graph)
            graph = graph.bind(durability="sync")

            async def persist(events: list[dict[str, Any]]) -> None:
                saved.extend(events)

            async def run_once(value: Any) -> str:
                errors: list[Any] = []
                with run_fence_scope(owner):
                    frames = [
                        frame
                        async for frame in stream_agent_response_langgraph(
                            graph,
                            value,
                            config,
                            run_id=run,
                            error_sink=errors,
                            persist_callback=persist,
                            output_policy=policy,
                            room_controls_enabled=asks,
                        )
                    ]
                if errors:
                    raise errors[0].error
                return "".join(frames)

            sent += await run_once(
                {"messages": [HumanMessage("문서를 정리해 주세요.", id="start")]}
            )
            if asks:
                [slot] = (await graph.aget_state(config)).interrupts
                assert slot.value["question"] == "어느 문서인가요?"
                reply = {"decisions": [{"type": "respond", "message": "새 문서"}]}
                sent += await run_once(Command(resume={slot.id: reply}))
            state = await graph.aget_state(config)

    messages = state.values["messages"]
    assert messages[-1].content == "새 문서로 정리했습니다."
    assert "새 문서로 정리했습니다." in sent
    assert SIGNATURE not in sent + repr(messages) + repr(saved)
    for request in wire.requests:
        assert bool(request.get("stream")) is not asks
    asked = ("user", "문서를 정리해 주세요.")
    tools = [("tool", "ask_user")] if asks else []
    (system,) = [mark for mark in cache_marks(wire.requests[0]) if mark[0] == "system"]
    assert cache_marks(wire.requests[0]) == [*tools, system, asked]
    if asks:
        assert [entry["name"] for entry in wire.requests[0]["tools"]] == ["ask_user"]
        called, result = wire.requests[1]["messages"][-2:]
        assert [block["type"] for block in called["content"]] == ["tool_use"]
        assert result["content"][0]["content"] == [text("새 문서")]
        assert cache_marks(wire.requests[1]) == [*tools, system, asked, ("user", "새 문서")]
