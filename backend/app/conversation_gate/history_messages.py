"""Read completed tool activity as history on an ordinary protected text turn."""

from __future__ import annotations

from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, ToolMessage

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.model_messages import message_text, safe_message
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.stream_text import checked_message_text
from app.guardrails.history import BLOCKED_ARGS, BLOCKED_RESULT, PLACEHOLDER
from app.schemas.conversation_graph_input import CHECKPOINT_TOOL_BLOCK_MARKER


def tool_history_text(message: BaseMessage) -> str:
    if (
        not isinstance(message, AIMessage)
        or not message.tool_calls
        or isinstance(message.content, str)
    ):
        return message_text(message)
    # Some providers repeat the typed call envelope inside the same content array.
    # Keep the accompanying prose. The historical call below has no executable arguments.
    text = [
        block
        for block in message.content
        if not isinstance(block, dict)
        or block.get("type") not in ("tool_call", "tool_use", "function_call")
    ]
    return message_text(message.model_copy(update={"content": text}))


async def _identity(policy: GatePolicy, value: object, direction: Direction) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return await inspect_text(policy, value, identifier="runtime", direction=direction)


async def safe_history_message(
    policy: GatePolicy, message: BaseMessage, *, direction: Direction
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
        call_id = await _identity(policy, message.tool_call_id, direction)
        blocked = (
            BLOCKED_RESULT in message.response_metadata or BLOCKED_ARGS in message.response_metadata
        )
        text = (
            PLACEHOLDER
            if blocked
            else await checked_message_text(policy, message_text(message), direction=direction)
        )
        return ToolMessage(
            id=ident, tool_call_id=call_id, name=name, content=text, status=message.status
        )
    if type(message) is AIMessage and message.tool_calls:
        if message.invalid_tool_calls or len(message.tool_calls) > 256:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        text_only = message.model_copy(
            update={
                "content": tool_history_text(message),
                "tool_calls": [],
                # A legacy arguments refusal accompanies the tool-call envelope. All arguments
                # have been removed, including each provider's duplicate representation.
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
        safe = await safe_message(policy, text_only, direction=direction)
        calls = [
            {
                "id": await _identity(policy, call["id"], direction),
                "name": await _identity(policy, call["name"], direction),
                "args": {},
                "type": "tool_call",
            }
            for call in message.tool_calls
        ]
        return safe.model_copy(update={"tool_calls": calls})
    return await safe_message(policy, message, direction=direction)
