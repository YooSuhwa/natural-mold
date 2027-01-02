"""Read completed tool activity as history on an ordinary protected text turn."""

from __future__ import annotations

from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, ToolMessage

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_saved_id
from app.conversation_gate.model_messages import (
    message_text,
    safe_message,
    without_copied_calls,
    without_thinking,
)
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.stream_text import checked_message_text
from app.conversation_gate.web_content import checked_connection_problem, checked_json
from app.guardrails.history import BLOCKED_ARGS, BLOCKED_RESULT, PLACEHOLDER
from app.schemas.conversation_graph_input import (
    CHECKPOINT_TOOL_BLOCK_MARKER,
    STEER_INPUT_MARKER,
    STEER_POSITION,
    public_steer_metadata,
)

_PERSON_DECISION = "moldy_person_decision"


def is_person_decision(message: ToolMessage) -> bool:
    """Whether LangChain's approval step wrote this in place of a result: a person's choice.

    Only that step sets ``lc_source`` on a tool message: a tool or an MCP server returns content.
    A protected chat keeps its own field instead, since the screen leaves out ``lc_source``.
    """
    fields = message.additional_kwargs
    return (
        fields.get("lc_source") == "hitl_interrupt_decision" or fields.get(_PERSON_DECISION) is True
    )


def tool_history_text(message: BaseMessage) -> str:
    if (
        not isinstance(message, AIMessage)
        or not message.tool_calls
        or isinstance(message.content, str)
    ):
        return message_text(message)
    text = [
        block
        for block in message.content
        if not isinstance(block, dict)
        or block.get("type") not in ("tool_call", "tool_use", "function_call")
    ]
    return message_text(message.model_copy(update={"content": text}))


async def _identity(
    policy: GatePolicy, value: object, direction: Direction, *, saved_call: bool = False
) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return await checked_saved_id(policy, value, direction=direction, tool=saved_call)


async def keep_steer_position(policy: GatePolicy, saved: BaseMessage, checked: BaseMessage) -> None:
    """The checked copy of what a person added while a run worked is still not a question."""
    if policy.surface != "web_chat" or not public_steer_metadata(saved.response_metadata):
        return
    position = saved.response_metadata[STEER_POSITION]
    previous = position["message_id"]
    if previous is not None:
        await _identity(policy, previous, "ingress", saved_call=True)
    if position["offset"] >= 2**53:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    checked.response_metadata.update({STEER_INPUT_MARKER: True, STEER_POSITION: dict(position)})


async def safe_history_message(
    policy: GatePolicy, message: BaseMessage, *, direction: Direction
) -> AnyMessage:
    """Check a saved message, which a chat without protection may have written.

    Such an answer still has what only its provider reads, so that is left out.
    """
    if type(message) is AIMessage:
        message = without_copied_calls(without_thinking(message))
    if type(message) not in (AIMessage, ToolMessage) or message.id is None:
        return await safe_tool_activity(policy, message, direction=direction, saved=True)
    if not 0 < len(message.id) <= 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    ident = await checked_saved_id(
        policy, message.id, direction=direction, tool=type(message) is ToolMessage
    )
    unnamed = message.model_copy(update={"id": None})
    safe = await safe_tool_activity(policy, unnamed, direction=direction, saved=True)
    return safe.model_copy(update={"id": ident})


async def safe_tool_activity(
    policy: GatePolicy,
    message: BaseMessage,
    *,
    direction: Direction,
    server_metadata: bool = True,
    saved: bool = False,
) -> AnyMessage:
    if policy.surface == "room_text" and (
        isinstance(message, ToolMessage) or isinstance(message, AIMessage) and message.tool_calls
    ):
        return await safe_message(policy, message, direction=direction)
    if type(message) is ToolMessage:
        ident = await _identity(policy, message.id, direction) if message.id is not None else None
        name = (
            await _identity(policy, message.name, direction) if message.name is not None else None
        )
        call_id = await _identity(policy, message.tool_call_id, direction, saved_call=saved)
        blocked = (
            BLOCKED_RESULT in message.response_metadata or BLOCKED_ARGS in message.response_metadata
        )
        text = (
            PLACEHOLDER
            if blocked
            else await checked_message_text(
                policy, message_text(message), direction=direction, own_chat=True
            )
        )
        return ToolMessage(
            id=ident,
            tool_call_id=call_id,
            name=name,
            content=text,
            status=message.status,
            artifact=await checked_connection_problem(policy, message.artifact),
            additional_kwargs={_PERSON_DECISION: True} if is_person_decision(message) else {},
        )
    if type(message) is AIMessage and message.tool_calls:
        if message.invalid_tool_calls or len(message.tool_calls) > 256:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        text_only = message.model_copy(
            update={
                "content": tool_history_text(message),
                "tool_calls": [],
                "response_metadata": {
                    k: v
                    for k, v in message.response_metadata.items()
                    if k != CHECKPOINT_TOOL_BLOCK_MARKER
                },
                "additional_kwargs": {
                    k: v for k, v in message.additional_kwargs.items() if k != "tool_calls"
                },
            }
        )
        safe = await safe_message(
            policy, text_only, direction=direction, server_metadata=server_metadata
        )
        calls = [
            {
                "id": await _identity(policy, call["id"], direction, saved_call=saved),
                "name": await _identity(policy, call["name"], direction),
                "args": await checked_json(policy, call["args"], direction=direction, own_chat=True)
                if policy.surface == "web_chat"
                else {},
                "type": "tool_call",
            }
            for call in message.tool_calls
        ]
        return safe.model_copy(update={"tool_calls": calls})
    return await safe_message(policy, message, direction=direction)
