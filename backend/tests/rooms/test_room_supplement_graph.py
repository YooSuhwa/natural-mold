"""Follow-ups that arrive during generation reach a new call in the same protected graph."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_agent_builder import build_agent
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate import model_middleware, room_model_materials, room_model_supplements
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION
from app.schemas.conversation_gate import GateMode
from app.services import room_followup_runtime
from tests.test_conversation_gate_model import _RecordingModel

type Receiver = tuple[RoomExecutionContext, AsyncMock, AsyncMock]


class _PausedModel(_RecordingModel):
    started: asyncio.Event
    release: asyncio.Event

    async def _agenerate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        if not self.seen:
            self.started.set()
            await self.release.wait()
        return self._generate(messages, **kwargs)


class _PausedStreamingModel(_PausedModel):
    async def _astream(
        self, messages: list[BaseMessage], **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        if not self.seen:
            self.started.set()
            await self.release.wait()
        response = self.responses[len(self.seen)]
        self.seen.append(list(messages))
        text = str(response.content)
        for part in (text[:3], text[3:]):
            yield ChatGenerationChunk(message=AIMessageChunk(content=part, id=response.id))


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Receiver:
    room = Mock(
        spec=RoomExecutionContext,
        tenant_id=uuid4(),
        run_id=uuid4(),
        control_version=ROOM_CONTROL_VERSION,
    )
    db = AsyncMock(spec=AsyncSession)
    register = AsyncMock()
    monkeypatch.setattr(model_middleware, "tenant_session", lambda _: nullcontext(db))
    monkeypatch.setattr(room_followup_runtime, "register_followup_runtime", register)
    monkeypatch.setattr(room_model_materials, "room_materials", lambda *_: nullcontext([]))
    monkeypatch.setattr(room_model_supplements, "told_supplements", AsyncMock(return_value=[]))
    return room, db, register


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("provider_id", [None, "provider-answer", "first-answer", "original"])
async def test_arrival_during_model_call_revisits_model_with_checked_followups(
    monkeypatch: pytest.MonkeyPatch,
    receiver: Receiver,
    mode: GateMode,
    streamed: bool,
    provider_id: str | None,
) -> None:
    room, db, register = receiver
    thread, run = str(uuid4()), room.run_id
    policy = GatePolicy(room.tenant_id, mode, surface="room_text")

    pending: list[HumanMessage] = []
    reads: list[tuple[frozenset[str], UUID]] = []

    @asynccontextmanager
    async def read(
        context: RoomExecutionContext,
        checked: GatePolicy,
        *,
        answered: frozenset[str],
        call_id: UUID,
    ) -> AsyncIterator[tuple[HumanMessage, ...]]:
        assert context is room and checked == policy
        reads.append((answered, call_id))
        current = tuple(pending)
        pending.clear()
        yield current

    async def has_pending(context: RoomExecutionContext) -> bool:
        assert context is room
        return bool(pending)

    monkeypatch.setattr(room_model_supplements, "room_supplements", read)
    monkeypatch.setattr(room_model_supplements, "has_pending_supplements", has_pending)
    confirm = AsyncMock()
    monkeypatch.setattr(room_model_supplements, "confirm_supplement_reply", confirm)
    model_class = _PausedStreamingModel if streamed else _PausedModel
    model = model_class(
        started=asyncio.Event(),
        release=asyncio.Event(),
        responses=[
            AIMessage(id="first-answer", content="First reply."),
            AIMessage(id=provider_id, content="Updated reply."),
        ],
    )
    store = InMemorySaver()
    saver = protect_checkpointer(store, policy, thread_id=thread, run_id=str(run))
    assert isinstance(saver, ProtectedCheckpointSaver)
    with model_middleware.chat_model_build(policy, room=room):
        graph = build_agent(model, [], "Help", checkpointer=saver)
    saver.bind_graph(graph)
    config = {"configurable": {"thread_id": thread, "moldy_run_id": str(run)}}
    wire = await graph.astream_events(
        {"messages": [HumanMessage(id="original", content="Original request")]},
        config,
        version="v3",
        durability="sync",
    )

    async def receive() -> list[dict]:
        return [event async for event in wire]

    task = asyncio.create_task(receive())
    try:
        async with asyncio.timeout(15):
            await model.started.wait()
            pending.extend(
                [
                    HumanMessage(content="Supplement A: reviewer@example.invalid"),
                    HumanMessage(content="Supplement B: append the table"),
                ]
            )
            model.release.set()
            if provider_id in {"first-answer", "original"} and not streamed:
                with pytest.raises(GateRejected) as denied:
                    await task
                assert denied.value.reason == GateReason.INVALID_ADMISSION
                confirm.assert_not_awaited()
                return
            events = await task
    finally:
        model.release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    register.assert_awaited_once_with(db, room, run)
    db.commit.assert_awaited_once()
    assert len(reads) == len(model.seen) == 2
    first_id = f"lc_run--{reads[0][1]}" if streamed else "first-answer"
    assert reads[0][0] == frozenset() and reads[1][0] == {first_id}
    [first, revised] = model.seen
    assert first[-1].content == "Original request"
    assert [m.type for m in revised[-3:]] == ["ai", "human", "human"]
    assert str(revised[-2].content).startswith("Supplement A:")
    assert ("reviewer@example.invalid" in str(revised[-2].content)) == (mode != "enforce")
    assert revised[-1].content == "Supplement B: append the table"
    state = await graph.aget_state(config)
    final_id = state.values["messages"][-1].id
    if streamed:
        assert final_id == f"lc_run--{reads[1][1]}"
    elif provider_id is not None:
        assert final_id == provider_id
    else:
        assert final_id == f"lc_run--{reads[1][1]}-0"
    confirm.assert_awaited_once_with(room, call_id=reads[1][1], reply_id=final_id)
    assert [(m.id, m.content) for m in state.values["messages"]] == [
        ("original", "Original request"),
        (first_id, "First reply."),
        (final_id, "Updated reply."),
    ]
    assert "Supplement A:" not in repr((store.storage, store.blobs, store.writes))
    assert "Supplement B:" not in repr(events)
    frames = [entry["params"]["data"][0] for entry in events if entry["method"] == "messages"]
    if streamed:
        assert [frame["id"] for frame in frames if frame["event"] == "message-start"] == [
            first_id,
            final_id,
        ]
        assert [
            frame["delta"]["text"] for frame in frames if frame["event"] == "content-block-delta"
        ] == [
            "Fir",
            "st reply.",
            "Upd",
            "ated reply.",
        ]
        assert sum(frame["event"] == "message-finish" for frame in frames) == 2
    else:
        assert [frame.id for frame in frames] == [first_id, final_id]


async def test_new_graph_registers_the_receiver_when_resuming_at_the_model(
    monkeypatch: pytest.MonkeyPatch, receiver: Receiver
) -> None:
    room, _, register = receiver
    monkeypatch.setattr(
        room_model_supplements, "room_supplements", lambda *_, **__: nullcontext(())
    )
    monkeypatch.setattr(
        room_model_supplements, "has_pending_supplements", AsyncMock(return_value=False)
    )
    policy = GatePolicy(room.tenant_id, "off", surface="room_text")
    model = _RecordingModel(responses=[AIMessage(id="continued-answer", content="Done.")])
    store = InMemorySaver()
    with model_middleware.chat_model_build(policy, room=room):
        original = build_agent(model, [], "Help", checkpointer=store)
        replacement = build_agent(model, [], "Help", checkpointer=store)
    config = {"configurable": {"thread_id": str(uuid4()), "moldy_run_id": str(room.run_id)}}
    await original.ainvoke(
        {"messages": [HumanMessage(content="Question")]}, config, interrupt_before=["model"]
    )
    assert (await original.aget_state(config)).next == ("model",)
    assert not model.seen and register.await_count == 1
    state = await replacement.ainvoke(None, config)
    assert state["messages"][-1].content == "Done." and len(model.seen) == 1
    assert register.await_count == 2
