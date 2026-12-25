"""Replace the ID of a model's answer or tool call when the ID fails the privacy check.

A provider makes these IDs of random letters and digits, and a few of them can read as a
phone number or, like ``70Kg``, a body weight. Nothing in the text tells that from a real one
put there, so the check stays as strict as it is and the ID goes: the call continues under one
that the server made, before the answer reaches the stream, the history or a tool. An answer
whose own ID fails is named after the run's model call, as one without an ID is.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.model_messages import without_copied_calls
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id

_MAX_LENGTH = 255
_DIRECTIONS: tuple[Direction, ...] = ("egress", "ingress")


async def _refused(policy: GatePolicy, ident: str) -> bool:
    """Whether a later check would take ``ident`` for something private.

    Any other failure is left to that check, which stops the run.
    """
    try:
        for direction in _DIRECTIONS:
            await inspect_text(policy, ident, identifier=True, direction=direction)
    except GateRejected as rejected:
        return rejected.reason == GateReason.POLICY_BLOCKED
    return False


def _renamed(value: Any, ids: Mapping[str, str]) -> Any:
    """``value`` with the IDs of its tool calls replaced, wherever the provider repeats them."""
    if isinstance(value, list):
        return [_renamed(item, ids) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: ids.get(item, item) if key in ("id", "call_id") and isinstance(item, str) else item
        for key, item in value.items()
    }


async def with_checked_call_ids(policy: GatePolicy, message: BaseMessage) -> BaseMessage:
    if not isinstance(message, AIMessage) or not message.tool_calls:
        return message
    message = without_copied_calls(message)
    ids: dict[str, str] = {}
    for call in message.tool_calls:
        ident = call.get("id")
        if (
            isinstance(ident, str)
            and 0 < len(ident) <= _MAX_LENGTH
            and ident not in ids
            and await _refused(policy, ident)
        ):
            ids[ident] = f"call_{new_model_call_id().hex}"
    if not ids:
        return message
    extra = {
        name: {ids.get(key, key): item for key, item in value.items()}
        if isinstance(value, dict)
        else _renamed(value, ids)
        for name, value in message.additional_kwargs.items()
    }
    return message.model_copy(
        update={
            "tool_calls": _renamed(message.tool_calls, ids),
            "content": _renamed(message.content, ids),
            "additional_kwargs": extra,
        }
    )


def check_call_ids(model: BaseChatModel, policy: GatePolicy) -> None:
    """Have ``model`` answer with checked IDs, so that its callbacks see the ones the run keeps."""
    generate = model._agenerate  # noqa: SLF001

    async def checked(*args: Any, **kwargs: Any) -> ChatResult:
        result = await generate(*args, **kwargs)
        for generation in result.generations:
            generation.message = await with_checked_call_ids(policy, generation.message)
            if await _refused(policy, generation.message.id or ""):
                generation.message.id = None
        return result

    object.__setattr__(model, "_agenerate", checked)


__all__ = ["check_call_ids", "with_checked_call_ids"]
