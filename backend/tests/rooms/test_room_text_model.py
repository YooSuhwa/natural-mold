"""The signed Room text surface stays text-only on real graphs for every PII mode."""

from dataclasses import replace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.room_text_surface import require_room_text_middleware
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.policy import GatePolicy
from app.dependencies import CurrentUser
from app.schemas.conversation_gate import GateMode
from app.services.conversation_agent_context import resolve_agent_context
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_conversation_gate_model import _build_agent, _RecordingModel


async def test_room_text_authorizes_one_model_without_resolving_tools_skills_or_children(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz.room_execution_scope import room_context_for_run
    from tests.authz.f05_support import per_user_tool

    rows = await seed_unit_room_execution(db)
    tool = await per_user_tool(db, rows.agent, owner=rows.actor.user_id)
    context = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    user = CurrentUser(context.user_id, "fixture@example.test", "Fixture")

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Room text turn tried to bind tools, skills or children")

    monkeypatch.setattr("app.services.chat_service.build_tools_config", unexpected)
    monkeypatch.setattr("app.services.chat_service.build_agent_skills", unexpected)
    monkeypatch.setattr(
        "app.services.conversation_agent_context.build_subagents_config", unexpected
    )
    policy = GatePolicy(context.tenant_id, "off", surface="room_text")
    cfg = await resolve_agent_context(
        db, context.conversation_id, user, context=context, room_text_policy=policy
    )
    assert cfg.access_plan is not None
    assert [link.tool_id for link in cfg.access_plan.tool_links] == [tool.id]
    assert cfg.room_text_only and not cfg.tools_config and not cfg.agent_skills
    assert cfg.subagents_config is None and cfg.model_id == str(rows.agent.model_id)
    with pytest.raises(GateRejected):
        await resolve_agent_context(
            db, context.conversation_id, user, context=rows.actor, room_text_policy=policy
        )


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_room_graph_checks_first_persistence_model_and_unsolicited_tool(
    mode: GateMode,
) -> None:
    policy = GatePolicy(uuid4(), mode, surface="room_text")
    personal = replace(policy, surface=None)
    assert personal.to_snapshot().get("surface") is None and personal.version != policy.version
    assert GatePolicy.from_snapshot(policy.tenant_id, policy.to_snapshot()) == policy
    thread_id, run_id = str(uuid4()), str(uuid4())
    secret = "room.fixture@example.invalid"
    store = InMemorySaver()
    saver = protect_checkpointer(store, policy, thread_id=thread_id, run_id=run_id)
    assert isinstance(saver, ProtectedCheckpointSaver)
    calls: list[str] = []

    @tool
    def publish_file(content: str) -> str:
        """Publish this file to the room."""
        calls.append(content)
        return "published"

    model = _RecordingModel(
        responses=[
            AIMessage(id="answer", content=f"Answer {secret}"),
            AIMessage(
                id="tool-request",
                content="",
                tool_calls=[
                    {"name": "publish_file", "args": {"content": "unsupported"}, "id": "call"}
                ],
            ),
        ]
    )
    graph = _build_agent(
        model, [publish_file], "System", checkpointer=saver, conversation_gate=policy
    )
    saver.bind_graph(graph)
    config = {"configurable": {"thread_id": thread_id, "moldy_run_id": run_id}}
    state = await graph.ainvoke(
        {"messages": [HumanMessage(id="intake", content=secret)]}, config, durability="sync"
    )
    assert isinstance(state["messages"][-1].content, str)
    assert (secret in state["messages"][-1].content) == (mode != "enforce")
    assert (secret in str(model.seen)) == (mode != "enforce")
    with pytest.raises(GateRejected) as denied:
        await graph.ainvoke(
            {"messages": [HumanMessage(id="followup", content="Next")]}, config, durability="sync"
        )
    assert denied.value.reason == GateReason.UNSUPPORTED_FIELD
    assert calls == []
    serialized = repr((store.storage, store.blobs, store.writes))
    assert "unsupported" not in serialized
    assert (secret in serialized) == (mode != "enforce")


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_room_native_events_hold_entire_answer_and_reject_tool_content(
    mode: GateMode,
) -> None:
    policy = GatePolicy(uuid4(), mode, surface="room_text", output_hold="complete")
    run, thread = str(uuid4()), str(uuid4())
    gate = NativeOutputGate(policy, run_id=run, thread_id=thread)

    async def project(seq: int, data: dict):
        return await gate.project(
            stored_protocol_event(
                run_id=run,
                thread_id=thread,
                seq=seq,
                method="messages",
                data=data,
            )
        )

    await project(0, {"event": "message-start", "id": "answer", "role": "assistant"})
    for i, text in enumerate(("A sentence. " * 24 + "room.fixture@", "example.invalid"), 1):
        assert not await project(
            i,
            {
                "event": "content-block-delta",
                "id": "answer",
                "index": 0,
                "delta": {"type": "text-delta", "text": text},
            },
        )
    result = await project(3, {"event": "message-finish", "id": "answer"})
    assert "A sentence." in repr(result)
    assert ("room.fixture@example.invalid" in repr(result)) == (mode != "enforce")
    with pytest.raises(GateRejected) as rejected:
        await project(
            4,
            {
                "type": "ai",
                "id": "tool-call",
                "content": "",
                "tool_calls": [
                    {"name": "publish_file", "id": "call", "args": {"content": "private"}}
                ],
            },
        )
    assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD


def test_room_text_rejects_active_auxiliary_providers_before_execution() -> None:
    require_room_text_middleware([{"type": "model_retry"}, {"type": "human_in_the_loop"}])
    for kind in ("openai_moderation", "llm_tool_selector", "anthropic_memory"):
        with pytest.raises(GateRejected) as denied:
            require_room_text_middleware([{"type": kind}])
        assert denied.value.status == 422
