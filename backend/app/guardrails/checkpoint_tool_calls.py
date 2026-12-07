"""Preserve a refused tool call without writing its secret to LangGraph's Send task."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

from app.guardrails.actions import block_notice
from app.guardrails.detectors import mask_secret_spans
from app.guardrails.history import (
    BLOCKED_ARGS,
    Slot,
    leaves,
    message_texts,
    rebuild,
    without_streamed_arguments,
)
from app.schemas.conversation_graph_input import CHECKPOINT_TOOL_BLOCK_MARKER

if TYPE_CHECKING:
    from app.guardrails.middleware import Guard


async def protect_tool_calls(guard: Guard, message: AIMessage) -> AIMessage:
    rule = guard.rules.rule_for("SECRET", "common", "tool_args")
    if not message.tool_calls or rule is None or rule.action != "block":
        return message
    records: dict[str, dict[str, Any]] = {}
    changes: dict[Slot, str] = {}
    for index, call in enumerate(message.tool_calls):
        call_id = call.get("id")
        entries = leaves(call.get("args"))
        if not call_id or not any(mask_secret_spans(text) != text for _, text in entries):
            continue
        texts = [await guard.restore(text, for_tools=True) for _, text in entries]
        checked = await guard.check(texts, "tool_args", message_ids=[call_id] * len(texts))
        denied = tuple(d for result in checked for d in result.decisions if d.action == "block")
        if not any(d.entity == "SECRET" for d in denied):
            continue
        records[call_id] = {
            "notice": block_notice(denied, "tool_args", guard.rules),
            "paths": [
                list(path)
                for (path, _), result in zip(entries, checked, strict=True)
                if result.blocked
            ],
        }
        for path, text in entries:
            masked = mask_secret_spans(text)
            if masked != text:
                changes[Slot(0, "arg", (index, *path))] = masked

    if not records:
        return message
    # Anthropic content blocks and OpenAI's original JSON may duplicate parsed arguments.
    for slot, text in message_texts(0, message):
        if slot.kind == "block" and isinstance(message.content, list):
            block = message.content[slot.key[0]]
            if isinstance(block, dict) and block.get("id") in records:
                changes[slot] = mask_secret_spans(text)
    masked_message = rebuild(message, changes)
    masked_message = without_streamed_arguments(masked_message, set(records))
    if isinstance(masked_message, AIMessageChunk):
        chunks = [c for c in masked_message.tool_call_chunks if c.get("id") not in records]
        masked_message = masked_message.model_copy(update={"tool_call_chunks": chunks})
    return masked_message.model_copy(
        update={
            "response_metadata": {
                **masked_message.response_metadata,
                CHECKPOINT_TOOL_BLOCK_MARKER: records,
            },
        }
    )


def pending_call_refusal(request: Any) -> ToolMessage | None:
    state = getattr(request, "state", None)
    messages = state.get("messages") if isinstance(state, Mapping) else None
    if not isinstance(messages, list):
        return None
    call = request.tool_call
    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        # A call ID may reappear on a later turn. Only its current issuer may deny it.
        if not any(t.get("id") == call["id"] for t in message.tool_calls):
            return None
        records = message.response_metadata.get(CHECKPOINT_TOOL_BLOCK_MARKER)
        entry = records.get(call["id"]) if isinstance(records, Mapping) else None
        if not isinstance(entry, Mapping):
            return None
        return ToolMessage(
            content=entry["notice"] + " 같은 인자로 다시 시도하지 마세요.",
            tool_call_id=call["id"],
            name=call.get("name"),
            status="error",
            response_metadata={BLOCKED_ARGS: entry["paths"]},
        )
    return None
