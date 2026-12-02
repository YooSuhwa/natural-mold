"""Adapt stream-mode AIMessageChunk text to the native checked-message lifecycle."""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.message_tools import checked_message_tool_calls, checked_tool_block
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import GatePolicy


@dataclass(slots=True)
class _Call:
    envelope: StoredProtocolEvent
    usage: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, str] = field(default_factory=dict)
    text_slots: dict[int, int] = field(default_factory=dict)


def _merge_fields(previous: dict[str, Any], latest: dict[str, Any]) -> None:
    # checked_usage_fields supplies only labels, finite numbers and their containers.
    # Chunk counts are snapshots of the same invocation, including provider zeros.
    for key, value in latest.items():
        if isinstance(value, dict):
            _merge_fields(previous.setdefault(key, {}), value)
        elif isinstance(value, int | float):
            previous[key] = max(previous.get(key) or 0, value)
        elif value is not None:
            previous[key] = value


def _derived(event: StoredProtocolEvent, data: dict[str, Any], tag: str) -> StoredProtocolEvent:
    key = json.dumps(
        [event["run_id"], event["seq"], event["id"], event["namespace"], data["id"], tag]
    )
    cursor = str(uuid5(NAMESPACE_URL, key))
    return {**event, "id": cursor, "upstream_event_id": cursor, "method": "messages", "data": data}


async def _chunk_parts(
    policy: GatePolicy, data: dict[str, Any]
) -> tuple[list[tuple[int, str]], list[dict[str, str]]]:
    if data.get("invalid_tool_calls"):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    chunks = data.get("tool_call_chunks", [])
    if not isinstance(chunks, list):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if len(chunks) > 256:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    calls: list[dict[str, str]] = []
    fragments: list[tuple[str, str]] = []
    for chunk in chunks:
        if not isinstance(chunk, dict) or chunk.get("type") != "tool_call_chunk":
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        checked = await checked_tool_block(policy, chunk)
        calls.append(checked)
        if not checked.get("id") or not checked.get("name"):
            fragments.append((checked.get("id", ""), checked.get("name", "")))
    complete = data.get("tool_calls", [])
    if not isinstance(complete, list) or len(complete) > 256:
        raise GateRejected(
            GateReason.LIMIT_EXCEEDED
            if isinstance(complete, list)
            else GateReason.UNSUPPORTED_FIELD
        )
    # LangChain may also parse an argument-only chunk into a second view whose
    # tool_call id or name is empty. Its authoritative fragment was checked above.
    complete = [
        item
        for item in complete
        if not (
            isinstance(item, dict)
            and item.get("type") == "tool_call"
            and (item.get("id") or "", item.get("name") or "") in fragments
        )
    ]
    calls.extend(await checked_message_tool_calls(policy, complete))
    content = data.get("content")
    if isinstance(content, str):
        return ([(0, content)] if content else []), calls
    if not isinstance(content, list):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if len(content) > 256:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    parts: list[tuple[int, str]] = []
    for block in content:
        if isinstance(block, str):
            index, text = 0, block
        elif isinstance(block, dict) and block.get("type") == "text":
            index, text = block.get("index", 0), block.get("text")
        elif isinstance(block, dict):
            calls.append(await checked_tool_block(policy, block))
            continue
        else:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if type(index) is not int or not 0 <= index < 256 or not isinstance(text, str):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        parts.append((index, text))
    return parts, calls


class LegacyMessageChunks:
    """Retain only usage and source envelopes. NativeMessageGate owns all pending text."""

    def __init__(self, policy: GatePolicy) -> None:
        self.policy = policy
        self._calls: dict[str, _Call] = {}

    def discard(self) -> None:
        self._calls.clear()

    async def feed(self, event: StoredProtocolEvent, identity: str) -> list[StoredProtocolEvent]:
        data = event["data"]
        if not isinstance(data, dict) or not identity or data.get("id") != identity:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        parts, tools = await _chunk_parts(self.policy, data)
        usage = await checked_usage_fields(self.policy, data)
        frames: list[StoredProtocolEvent] = []
        envelope: StoredProtocolEvent = {**event, "data": {}}
        call = self._calls.get(identity)
        if call is None:
            if len(self._calls) >= 32:
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            self._calls[identity] = call = _Call(envelope)
            start = {"event": "message-start", "id": identity, "role": "ai", **usage}
            frames.append(_derived(envelope, start, "start"))
        call.envelope = envelope
        _merge_fields(call.usage, usage)
        for offset, (index, text) in enumerate(parts):
            if index not in call.text_slots and index < max(call.text_slots, default=-1):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            # A provider's content list can include tools between its text indices.
            # Only the text blocks participate in the original joined-message check.
            slot = call.text_slots.setdefault(index, len(call.text_slots) + len(call.tools))
            delta = {
                "event": "content-block-delta",
                "id": identity,
                "index": slot,
                "delta": {"type": "text-delta", "text": text},
            }
            frames.append(_derived(envelope, delta, f"part-{offset}"))
        for tool in tools:
            call_id, name = tool.get("id"), tool.get("name")
            if not call_id or not name:
                continue
            if call_id in call.tools:
                if call.tools[call_id] != name:
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                continue
            slot = len(call.text_slots) + len(call.tools)
            call.tools[call_id] = name
            block = {
                "event": "content-block-finish",
                "id": identity,
                "index": slot,
                "content": {"type": "tool_call", "id": call_id, "name": name},
            }
            frames.append(_derived(envelope, block, f"tool-{slot}"))
        if len(call.text_slots) + len(call.tools) > 256:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        if frames:
            # Keep the incoming message cursor on the final projected part.
            frames[-1] = {
                **frames[-1],
                "id": event["id"],
                "upstream_event_id": event["upstream_event_id"],
            }
        return frames

    def finish(
        self, event: StoredProtocolEvent, identities: Collection[str] | None = None
    ) -> list[StoredProtocolEvent]:
        # _serialize_message_like omits chunk_position. The successful run terminal
        # is authoritative even for providers that emitted no terminal usage chunk.
        frames: list[StoredProtocolEvent] = []
        for identity in tuple(self._calls):
            if identities is not None and identity not in identities:
                continue
            call = self._calls.pop(identity)
            finish = {"event": "message-finish", "id": identity, **call.usage}
            base: StoredProtocolEvent = {
                **call.envelope,
                "seq": event["seq"],
                "id": event["id"],
                "timestamp": event["timestamp"],
            }
            frames.append(_derived(base, finish, "finish"))
        return frames
