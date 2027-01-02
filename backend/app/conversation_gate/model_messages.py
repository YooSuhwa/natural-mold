"""Canonical text messages shared by the protected model and checkpoint writers."""

from __future__ import annotations

import re
from typing import Any, cast
from uuid import UUID

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.ai import UsageMetadata

from app.agent_runtime.attachment_inputs import ATTACHMENT_REFS_KEY
from app.agent_runtime.claude_cache_marks import NOTICE_NAME
from app.agent_runtime.message_ids import is_auto_message_id
from app.agent_runtime.runtime.memory_recall_middleware import RECALL_MESSAGE_NAME
from app.agent_runtime.runtime.root_context import RoomInstructionMiddleware
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import (
    checked_history_input_id,
    checked_saved_reference,
    is_delegated_input,
)
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.stream_text import checked_message_text
from app.guardrails.history import (
    BLOCKED_INPUTS,
    BLOCKED_SLOTS,
    REFUSED_INPUTS,
    THINKING_BLOCKS,
)
from app.schemas.conversation_graph_input import (
    CHECKPOINT_BLOCK_MARKER,
    CHECKPOINT_TOOL_BLOCK_MARKER,
    INBOX_AUTHOR,
    INBOX_INPUT_MARKER,
    OMITTED_MEDIA_KEY,
    STEER_INPUT_MARKER,
    validated_steer_metadata,
)
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES


def message_text(message: BaseMessage) -> str:
    if isinstance(message.content, str):
        if len(message.content) > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        return message.content
    parts: list[str] = []
    size = 0
    for block in message.content:
        if isinstance(block, str):
            parts.append(block)
        elif (
            isinstance(block, dict)
            and block.get("type") in ("text", "output_text")
            and isinstance(block.get("text"), str)
        ):
            parts.append(block["text"])
        else:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        size += len(parts[-1])
        if size > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
    return "".join(parts)


def without_thinking(message: AIMessage) -> AIMessage:
    """Drop the model's private reasoning, which this surface never shows or saves.

    Anthropic takes the next request without it, but only when every such block is gone.
    """
    if isinstance(message.content, str):
        return message
    return message.model_copy(
        update={"content": [block for block in message.content if not is_thinking(block)]}
    )


def without_copied_calls(message: AIMessage) -> AIMessage:
    """Drop the copies of its calls that Gemini and OpenAI's Responses API add to an answer.

    Everything reads ``tool_calls``, which is checked. Nobody checks or needs the copy.
    """
    if not message.tool_calls:
        return message
    known = {call.get("id") for call in message.tool_calls}
    content = message.content
    if isinstance(content, list):
        content = [
            block
            for block in content
            if not isinstance(block, dict)
            or block.get("type") != "function_call"
            or block.get("call_id") not in known
        ]
    extra = {k: v for k, v in message.additional_kwargs.items() if k != "function_call"}
    return message.model_copy(update={"content": content, "additional_kwargs": extra})


def is_thinking(block: object) -> bool:
    """LangChain streams a redacted thinking block inside a ``non_standard`` one."""
    if isinstance(block, dict) and block.get("type") == "non_standard":
        block = block.get("value")
    return isinstance(block, dict) and block.get("type") in THINKING_BLOCKS


async def _refusal_metadata(
    policy: GatePolicy, message: BaseMessage, direction: Direction
) -> dict[str, Any]:
    """Keep refusal references so previously refused content stays hidden in future history."""
    metadata = message.response_metadata
    safe: dict[str, Any] = {}
    for key in (BLOCKED_INPUTS, REFUSED_INPUTS):
        if key not in metadata:
            continue
        refs = metadata[key]
        if not isinstance(refs, list):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        for ref in refs:
            if isinstance(ref, str):
                if is_private_egress_identifier(ref):
                    raise GateRejected(GateReason.POLICY_BLOCKED)
                await checked_history_input_id(policy, ref, direction=direction)
            elif type(ref) is not int or ref < 0:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        safe[key] = list(refs)
    if "moldy_recovery_input_run" in metadata:
        if not isinstance(message, HumanMessage):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        marker = metadata["moldy_recovery_input_run"]
        if marker != "existing-message":
            try:
                if not isinstance(marker, str) or str(UUID(marker)) != marker:
                    raise ValueError
            except ValueError:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
        if is_private_egress_identifier(marker):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        safe["moldy_recovery_input_run"] = marker
    if INBOX_INPUT_MARKER in metadata:
        if metadata[INBOX_INPUT_MARKER] is not True or not isinstance(message, HumanMessage):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        safe[INBOX_INPUT_MARKER] = True
    if BLOCKED_SLOTS in metadata:
        slots = metadata[BLOCKED_SLOTS]
        if not isinstance(slots, list):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        safe[BLOCKED_SLOTS] = []
        for ref in slots:
            if (
                not isinstance(ref, dict)
                or not isinstance(ref.get("id"), str)
                or ref.get("kind") not in ("content", "block")
                or not isinstance(ref.get("key"), list)
                or not all(type(p) is int or p == "text" for p in ref["key"])
                or "digest" in ref
                and (
                    not isinstance(ref["digest"], str)
                    or not re.fullmatch(r"[0-9a-f]{16}", ref["digest"])
                )
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            if is_private_egress_identifier(ref["id"]) or (
                "digest" in ref and is_private_egress_identifier(ref["digest"])
            ):
                raise GateRejected(GateReason.POLICY_BLOCKED)
            ident = await checked_saved_reference(policy, ref["id"], direction=direction)
            whole = {"id": ident, "kind": "content", "key": []}
            if whole not in safe[BLOCKED_SLOTS]:
                safe[BLOCKED_SLOTS].append(whole)
            if "digest" in ref:
                await inspect_text(policy, ref["digest"], identifier=True, direction=direction)
                safe[BLOCKED_SLOTS].append(
                    {
                        "id": ident,
                        "kind": ref["kind"],
                        "key": list(ref["key"]),
                        "digest": ref["digest"],
                    }
                )
    return safe


async def safe_message(
    policy: GatePolicy,
    message: BaseMessage,
    *,
    direction: Direction,
    server_metadata: bool = True,
    model_system: bool = False,
) -> AnyMessage:
    extra = {}
    if policy.surface == "web_chat":
        from app.conversation_gate.history_messages import safe_tool_activity
        from app.conversation_gate.web_content import checked_uploads

        if type(message) is ToolMessage or type(message) is AIMessage and message.tool_calls:
            return await safe_tool_activity(
                policy, message, direction=direction, server_metadata=server_metadata
            )
        if type(message) is HumanMessage and ATTACHMENT_REFS_KEY in message.additional_kwargs:
            kwargs = dict(message.additional_kwargs)
            extra[ATTACHMENT_REFS_KEY] = await checked_uploads(
                policy, kwargs.pop(ATTACHMENT_REFS_KEY), direction
            )
            message = message.model_copy(update={"additional_kwargs": kwargs})
    if policy.surface == "room_text":
        from app.conversation_gate.room_model_tools import (
            checked_room_ai_message,
            checked_room_tool_message,
        )

        if type(message) is ToolMessage:
            return await checked_room_tool_message(policy, message, direction=direction)
        if type(message) is AIMessage and message.tool_calls:
            return await checked_room_ai_message(
                policy, message, direction=direction, server_metadata=server_metadata
            )
    if type(message) not in (AIMessage, HumanMessage, SystemMessage):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if STEER_INPUT_MARKER in message.response_metadata:
        try:
            if not (
                policy.surface == "web_chat"
                and server_metadata
                and type(message) is HumanMessage
                and message.id
                and str(UUID(message.id)) == message.id
                and UUID(message.id).version == 5
                and validated_steer_metadata(message.response_metadata)
                and isinstance(message.content, str)
                and not extra
                and not message.additional_kwargs
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        except ValueError:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if (
        {CHECKPOINT_BLOCK_MARKER, CHECKPOINT_TOOL_BLOCK_MARKER}.intersection(
            message.response_metadata
        )
        or {ATTACHMENT_REFS_KEY, OMITTED_MEDIA_KEY}.intersection(message.additional_kwargs)
        or message.additional_kwargs.get("tool_calls")
        or message.additional_kwargs.get("function_call")
        or isinstance(message, AIMessage)
        and (message.tool_calls or message.invalid_tool_calls)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    text = await checked_message_text(
        policy,
        message_text(message),
        direction=direction,
        model_system=model_system and type(message) is SystemMessage,
        own_chat=isinstance(message, AIMessage)
        or (isinstance(message, HumanMessage) and is_delegated_input()),
    )
    ident = message.id
    if ident is not None:
        if is_private_egress_identifier(ident):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        if isinstance(message, HumanMessage):
            await checked_history_input_id(policy, ident, direction=direction)
        else:
            await inspect_text(
                policy,
                ident,
                identifier="server"
                if is_auto_message_id(ident)
                else "runtime"
                if isinstance(message, AIMessage)
                else True,
                direction=direction,
            )
    metadata = await _refusal_metadata(policy, message, direction) if server_metadata else {}
    if isinstance(message, AIMessage):
        fields = await checked_usage_fields(
            policy,
            {
                "usage_metadata": message.usage_metadata,
                "response_metadata": message.response_metadata,
            },
        )
        usage = fields.get("usage_metadata")
        if usage is not None:
            reported_total = (message.usage_metadata or {}).get("total_tokens")
            usage["total_tokens"] = (
                reported_total
                if type(reported_total) is int and 0 <= reported_total < 1 << 53
                else usage["input_tokens"] + usage["output_tokens"]
            )
        marker = message.additional_kwargs.get("moldy_stop")
        if (
            server_metadata
            and policy.surface == "web_chat"
            and direction == "egress"
            and isinstance(marker, dict)
            and marker.get("code") == "quota_exceeded"
        ):
            from app.schemas.ag_ui_snapshot import SnapshotQuotaStop

            try:
                recovery = SnapshotQuotaStop.model_validate(marker)
            except ValueError:
                pass
            else:
                extra["moldy_stop"] = {
                    "code": "quota_exceeded",
                    **recovery.model_dump(mode="json"),
                }
        return AIMessage(
            additional_kwargs=extra,
            id=ident,
            content=text,
            response_metadata={**metadata, **fields.get("response_metadata", {})},
            usage_metadata=cast(UsageMetadata | None, usage),
        )
    if isinstance(message, SystemMessage):
        return SystemMessage(id=ident, content=text, response_metadata=metadata)
    kept = (INBOX_AUTHOR, RECALL_MESSAGE_NAME, NOTICE_NAME)
    name = message.name if message.name in kept else None
    if policy.surface == "room_text" and message.name == RoomInstructionMiddleware.message_name:
        name = message.name
    return HumanMessage(
        id=ident, content=text, name=name, response_metadata=metadata, additional_kwargs=extra
    )
