"""Exercise the framework's interrupted-call repair with the protected web path."""

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime
from langgraph.types import Overwrite

from app.agent_runtime.protocol_events import stored_protocol_event
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.native_stream import NativeMessageGate
from app.conversation_gate.policy import GatePolicy

pytestmark = pytest.mark.asyncio
_CONTACT = "repair@example.invalid"
_NODE = "PatchToolCallsMiddleware.before_agent"
_PATH = f"~__pregel_pull, {_NODE}"
_POLICY = GatePolicy(
    tenant_id=UUID("ea532165-e19b-401c-8903-0ce34efbca07"), mode="enforce", surface="web_chat"
)


def _patch() -> list[Any]:
    messages = [
        HumanMessage(content=f"Prepare a presentation for {_CONTACT}", id="request"),
        AIMessage(
            content="",
            id="choice",
            tool_calls=[{"id": "call-office", "name": "execute_in_skill", "args": {}}],
        ),
        HumanMessage(content="Can we continue?", id="again"),
    ]
    update = PatchToolCallsMiddleware().before_agent({"messages": messages}, Runtime())
    assert update is not None
    return update["messages"]


async def _open(
    policy: GatePolicy,
) -> tuple[ProtectedCheckpointSaver, InMemorySaver, RunnableConfig]:
    upstream = InMemorySaver()
    saver = ProtectedCheckpointSaver(upstream, policy, thread_id=str(uuid4()), run_id=str(uuid4()))
    saver.bind_graph(SimpleNamespace(nodes={_NODE, "model"}, channels={"messages", "__start__"}))
    config: RunnableConfig = {"configurable": {"thread_id": saver.thread_id, "checkpoint_ns": ""}}
    return saver, upstream, await saver.aput(config, empty_checkpoint(), {}, {})


async def test_repair_persists_rechecked_history_and_one_failed_tool_response() -> None:
    saver, upstream, config = await _open(_POLICY)
    messages = _patch()
    await saver.aput_writes(config, [("messages", messages)], str(uuid4()), _PATH)
    for view in (upstream, saver):
        row = await view.aget_tuple(config)
        assert row and row.pending_writes and len(row.pending_writes) == 1
        _, channel, written = row.pending_writes[0]
        assert channel == "messages"
        assert isinstance(written, Overwrite)
        clean = written.value
        assert _CONTACT not in repr(clean)
        assert [m.type for m in clean] == ["human", "ai", "tool", "human"]
        assert isinstance(clean[2], ToolMessage)
        assert clean[2].status == "error" and clean[2].tool_call_id == "call-office"
        assert clean[-1].content == "Can we continue?"


@pytest.mark.parametrize(
    "variant", ["wrong_task", "ordinary_id", "body", "mixed", "empty", "start", "blocked", "other"]
)
async def test_untrusted_resets_fail_without_any_partial_write(variant: str) -> None:
    policy = GatePolicy(
        tenant_id=uuid4(),
        mode="enforce",
        action="block" if variant == "blocked" else "redact",
        surface=None if variant == "other" else "web_chat",
    )
    saver, upstream, config = await _open(policy)
    patch = _patch()
    key = "messages"
    path = _PATH
    if variant == "wrong_task":
        path = "~__pregel_pull, model"
    elif variant == "ordinary_id":
        patch[0] = RemoveMessage(id="request")
    elif variant == "body":
        patch[0] = patch[0].model_copy(update={"additional_kwargs": {"test": _CONTACT}})
    elif variant == "mixed":
        patch.append(RemoveMessage(id=REMOVE_ALL_MESSAGES))
    elif variant == "empty":
        patch = patch[:1]
    elif variant == "start":
        key = "__start__"
    with pytest.raises(GateRejected):
        await saver.aput_writes(
            config,
            [(key, patch if key == "messages" else {"messages": patch})],
            str(uuid4()),
            path,
        )
    row = await upstream.aget_tuple(config)
    assert row and not row.pending_writes


def _event(method: str, data: dict[str, Any]) -> Any:
    return stored_protocol_event(
        method=method, seq=0, run_id=str(uuid4()), thread_id="thread", data=data
    )


async def test_web_reset_is_internal_and_never_becomes_a_message() -> None:
    gate = NativeMessageGate(_POLICY)
    reset = _patch()[0].model_dump()
    assert (
        await gate.project(_event("messages", {**reset, "metadata": {"private": _CONTACT}})) == []
    )
    for incorrect in ({"id": "request"}, {"content": _CONTACT}, {"type": "unknown"}):
        with pytest.raises(GateRejected):
            await NativeMessageGate(_POLICY).project(_event("messages", {**reset, **incorrect}))


async def test_repaired_history_is_not_announced_as_new_content() -> None:
    batch = [row.model_dump() for row in _patch()]
    event = _event("updates", {_NODE: {"messages": batch}})
    assert await protect_native_fields(event, _POLICY) == []
    with pytest.raises(GateRejected):
        await protect_native_fields(_event("updates", {"model": {"messages": batch}}), _POLICY)
