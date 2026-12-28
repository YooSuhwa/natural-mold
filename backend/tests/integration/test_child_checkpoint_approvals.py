"""Only the actions selected by the paused graph can supply redacted edit values."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.types import Interrupt, Send, interrupt

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.models.conversation import Conversation
from app.services.conversation_resume_checkpoint_args import (
    REDACTED_PLACEHOLDER,
    RedactedResumeArgsUnavailable,
    restore_redacted_resume_payload,
)
from app.services.conversation_resume_types import (
    ResumePayload,
    SubmittedInterruptResponse,
    ThreadInterrupt,
)
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat, active_chat
from tests.integration.test_prepared_checkpoint_pg import pg_saver

__all__ = ["active_chat", "pg_saver"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _config(chat: ActiveChat) -> RunnableConfig:
    scope = unit_context(chat.user_id)
    return {
        "configurable": run_configurable(str(chat.conversation_id), chat.run_id, scope.tenant_id)
    }


def _request(*actions: dict[str, Any]) -> None:
    interrupt(
        {
            "action_requests": list(actions),
            "review_configs": [
                {"action_name": "send", "allowed_decisions": ["approve", "edit", "reject"]}
                for _ in actions
            ],
        }
    )


async def _edited(chat: ActiveChat, selected: Interrupt, slots: tuple[Interrupt, ...]) -> list[str]:
    pending: list[ThreadInterrupt] = [
        {"id": slot.id, "ns": [], "value": redact_protocol_data("values", slot.value)}
        for slot in slots
    ]
    response = {
        "decisions": [
            {"type": "edit", "edited_action": {"args": {"token": REDACTED_PLACEHOLDER}}}
            for _ in selected.value["action_requests"]
        ]
    }
    submitted = SubmittedInterruptResponse(selected.id, (), response)
    async with chat.sessions() as db:
        payload = await restore_redacted_resume_payload(
            conversation=await db.get_one(Conversation, chat.conversation_id),
            resume=ResumePayload({selected.id: response}, selected.id, (submitted,)),
            pending_interrupts=pending,
            db=db,
            context=unit_context(chat.user_id),
        )
    return [
        decision["edited_action"]["args"]["token"] for decision in payload[selected.id]["decisions"]
    ]


@pytest.mark.parametrize("depth", [1, 2])
async def test_edit_uses_the_requesting_child_without_enumerating_the_thread(
    active_chat: ActiveChat,
    pg_saver: AsyncPostgresSaver,
    monkeypatch: pytest.MonkeyPatch,
    depth: int,
) -> None:
    def ask(state: MessagesState) -> dict[str, Any]:
        _request({"name": "send", "args": {"token": state["messages"][-1].content}})
        return {}

    leaf = StateGraph(MessagesState)
    leaf.add_node("review", ask).set_entry_point("review")
    children = [leaf.compile()]

    def delegate(index: int):
        async def call(state: MessagesState) -> dict[str, Any]:
            await children[index].ainvoke(state, durability="sync")
            return {}

        return call

    for index in range(depth - 1):
        parent = StateGraph(MessagesState)
        parent.add_node("tools", delegate(index)).set_entry_point("tools")
        children.append(parent.compile())

    root = StateGraph(MessagesState)
    root.add_node("tools", delegate(depth - 1))
    root.add_conditional_edges(
        START,
        lambda _: [
            Send("tools", {"messages": [HumanMessage(content=token)]})
            for token in ("first", "second")
        ],
    )
    graph = root.compile(checkpointer=pg_saver)
    paused = await graph.ainvoke(
        {"messages": [HumanMessage(content="delegate")]}, _config(active_chat), durability="sync"
    )
    slots = tuple(paused["__interrupt__"])
    assert {slot.value["action_requests"][0]["args"]["token"] for slot in slots} == {
        "first",
        "second",
    }

    def no_history(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Approval edits should read only the checkpoints asking for this interrupt")

    monkeypatch.setattr(pg_saver, "alist", no_history)
    for selected in reversed(slots):
        assert await _edited(active_chat, selected, slots) == [
            selected.value["action_requests"][0]["args"]["token"]
        ]


@pytest.mark.parametrize(
    ("asked", "visible", "identifier", "masked", "expected"),
    [
        ((0,), (None, None), None, False, ["first"]),
        ((1,), (None, None), None, False, ["second"]),
        ((0, 1), (None, None), None, False, ["first", "second"]),
        ((1,), (True, 1), None, True, ["second"]),
        ((1,), (False, 0), None, True, ["second"]),
        ((1,), (None, None), "call-1", True, ["second"]),
        ((1,), (None, None), None, True, None),
        ((1,), (1, 1.0), None, True, None),
    ],
)
async def test_edit_of_one_or_both_calls_to_the_same_tool(
    active_chat: ActiveChat,
    pg_saver: AsyncPostgresSaver,
    asked: tuple[int, ...],
    visible: tuple[Any, Any],
    identifier: str | None,
    masked: bool,
    expected: list[str] | None,
) -> None:
    message = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "send",
                "id": f"call-{i}",
                "args": {"token": token, "to": [{"value": visible[i]}]},
            }
            for i, token in enumerate(("first", "second"))
        ],
    )

    def ask(state: MessagesState) -> dict[str, Any]:
        actions: list[dict[str, Any]] = []
        for index in asked:
            args = dict(message.tool_calls[index]["args"])
            if masked:
                args["token"] = REDACTED_PLACEHOLDER
            action: dict[str, Any] = {"name": "send", "args": args}
            if identifier is not None:
                action["tool_call_id"] = identifier
            actions.append(action)
        _request(*actions)
        return {}

    root = StateGraph(MessagesState)
    root.add_node("review", ask).set_entry_point("review")
    graph = root.compile(checkpointer=pg_saver)
    paused = await graph.ainvoke({"messages": [message]}, _config(active_chat), durability="sync")
    (selected,) = paused["__interrupt__"]
    if expected is None:
        with pytest.raises(RedactedResumeArgsUnavailable):
            await _edited(active_chat, selected, (selected,))
    else:
        assert await _edited(active_chat, selected, (selected,)) == expected
