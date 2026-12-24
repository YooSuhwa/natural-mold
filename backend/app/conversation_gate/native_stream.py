"""Project an ordinary run's model messages before any journal, broker or trace write."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import NAMESPACE_URL, uuid5

from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.runtime.model_response_content import limit_in_metadata
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.legacy_message import LegacyMessageChunks
from app.conversation_gate.message_tools import checked_message_tool_calls, checked_tool_block
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import RoomControls
from app.conversation_gate.stream_text import checked_prefix
from app.conversation_gate.tool_repair import is_reset
from app.conversation_gate.web_content import checked_json
from app.guardrails.history import THINKING_BLOCKS
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_MAX_BLOCKS: Final = 256
_MAX_MESSAGES: Final = 32
_FIRST_CHECK_BYTES: Final = 128
_MAX_CHECK_INTERVAL_BYTES: Final = 16 * 1024
_PENDING_SECONDS = 30.0
_ASSISTANT = frozenset({"ai", "assistant", "aimessage", "aimessagechunk"})
_UNSENT_BLOCKS = frozenset({"reasoning", "reasoning-delta", "non_standard"})
_OTHER_ROLES = frozenset({"human", "user", "system", "tool", "toolmessage"})


def _size(text: str) -> int:
    if len(text) > MAX_QUEUE_INPUT_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if size > MAX_QUEUE_INPUT_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    return size


@dataclass(slots=True)
class _Block:
    kind: str
    parts: list[str] = field(default_factory=list)
    size: int = 0
    finished: bool = False


@dataclass(slots=True)
class _Message:
    identity: str
    blocks: list[_Block] = field(default_factory=list)
    released: str = ""
    size: int = 0
    next_check: int = _FIRST_CHECK_BYTES
    last_check_size: int = 0
    last_check_time: float = 0
    timer: asyncio.TimerHandle | None = None

    def record(
        self, index: object, text: str, *, replace: bool, finished: bool, kind: str = "text"
    ) -> None:
        if type(index) is not int or not 0 <= index <= len(self.blocks):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if index >= _MAX_BLOCKS:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        if index == len(self.blocks):
            self.blocks.append(_Block(kind))
        block = self.blocks[index]
        if block.finished or block.kind != kind:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        size = _size(text)
        updated_size = self.size + size - (block.size if replace else 0)
        if updated_size > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        if replace:
            block.parts = [text]
            block.size = size
        elif text:
            block.parts.append(text)
            block.size += size
        self.size = updated_size
        block.finished = finished

    def cumulative(self, *, final: bool) -> str:
        parts: list[str] = []
        for block in self.blocks:
            parts.extend(block.parts)
            if not final and not block.finished and block.kind != "thinking":
                break
        return "".join(parts)


class NativeMessageGate:
    """One validated run namespace, with a separate buffer for each open message."""

    def __init__(
        self,
        policy: GatePolicy,
        *,
        on_timeout: Callable[[], None] | None = None,
        room_tools: RoomControls = frozenset(),
    ) -> None:
        self.policy = policy
        self._room_tools = room_tools
        self._messages: dict[str, _Message | None] = {}
        self._closed: set[str] = set()
        self._legacy = LegacyMessageChunks(policy)
        self._failure: GateReason | None = None
        self._on_timeout = on_timeout

    @property
    def pending(self) -> bool:
        return self._failure is not None or bool(self._messages)

    @property
    def buffered_bytes(self) -> int:
        return sum(message.size for message in self._messages.values() if message is not None)

    @property
    def identity_count(self) -> int:
        return len(self._closed) + len(self._messages)

    def discard(self) -> None:
        for identity, message in self._messages.items():
            if message is not None:
                self._closed.add(identity)
                if message.timer is not None:
                    message.timer.cancel()
        self._messages.clear()
        self._legacy.discard()

    def _expire(self) -> None:
        self.discard()
        self._failure = GateReason.TIMEOUT
        if self._on_timeout is not None:
            self._on_timeout()

    def finish(self) -> None:
        """On a clean run terminal, only completed messages may have been delivered."""
        if self._failure is not None:
            raise GateRejected(self._failure)
        if any(message is not None for message in self._messages.values()):
            self.discard()
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        self.discard()

    async def flush_legacy(self, event: StoredProtocolEvent) -> list[StoredProtocolEvent]:
        """Only successful termination proves a fallback stream's last chunk has arrived."""
        result: list[StoredProtocolEvent] = []
        for frame in self._legacy.finish(event):
            result.extend(await self.project(frame))
        return result

    def _close(self, identity: str) -> None:
        if len(self._closed) >= 1024:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        self._closed.add(identity)

    async def project(self, event: StoredProtocolEvent) -> list[StoredProtocolEvent]:
        if self._failure is not None:
            raise GateRejected(self._failure)
        try:
            result = await self._project(event)
            if self._failure is not None:
                raise GateRejected(self._failure)
            return result
        except GateRejected as error:
            self.discard()
            self._failure = error.reason
            raise

    async def _identity(self, event: StoredProtocolEvent, data: Mapping[str, Any]) -> str:
        value = data.get("message_id", data.get("id"))
        if value is None or value == "":
            return str(uuid5(NAMESPACE_URL, f"{event['run_id']}/{event['id']}/message"))
        if not isinstance(value, str) or len(value) > 200:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        await inspect_text(self.policy, value, identifier="runtime", direction="egress")
        return value

    async def _project(self, event: StoredProtocolEvent) -> list[StoredProtocolEvent]:
        data = event["data"]
        if event["method"] != "messages" or not isinstance(data, dict):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if self.policy.surface == "web_chat" and is_reset(data):
            return []
        life = data.get("event")
        raw_role = data.get("type") or data.get("role") or ""
        if not isinstance(raw_role, str) or len(raw_role) > 16:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        role = raw_role.lower()
        if "message_id" in data and "id" in data and data["id"] != data["message_id"]:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if life == "message-start":
            if len(self._messages) >= _MAX_MESSAGES:
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            identity = await self._identity(event, data)
            if (
                identity in self._messages
                or identity in self._closed
                or role not in _ASSISTANT | _OTHER_ROLES
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            if role not in _ASSISTANT:
                self._messages[identity] = None
                return []
            self._messages[identity] = _Message(identity)
            start = {"event": life, "id": identity, "role": "ai"}
            start.update(await checked_usage_fields(self.policy, data))
            return [{**event, "data": start}]
        if life is None:
            if role in _OTHER_ROLES:
                return []
            if role == "aimessagechunk":
                identity = await self._identity(event, data)
                result = []
                for frame in await self._legacy.feed(event, identity):
                    result.extend(await self._project(frame))
                return result
            if role in _ASSISTANT:
                return await self._plain_message(event, data)
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        identity = data.get("id", data.get("message_id"))
        if identity is None and len(self._messages) == 1:
            identity = next(iter(self._messages))
        if not isinstance(identity, str) or identity not in self._messages:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        message = self._messages[identity]
        if message is None:
            if life == "message-finish":
                del self._messages[identity]
            return []
        if life == "message-finish":
            suffix = await self._release(message, final=True)
            finish = {"event": life, "id": message.identity}
            finish.update(await checked_usage_fields(self.policy, data))
            if message.timer is not None:
                message.timer.cancel()
            self._messages.pop(identity, None)
            self._close(identity)
            result: list[StoredProtocolEvent] = []
            if suffix:
                delta = self._delta(event, message.identity, suffix)
                key = [event["run_id"], event["namespace"], event["id"], identity, "checked-tail"]
                cursor = str(uuid5(NAMESPACE_URL, json.dumps(key)))
                result.append({**delta, "id": cursor, "upstream_event_id": cursor})
            result.append({**event, "data": finish})
            return result
        block_finish = life == "content-block-finish"
        if life == "content-block-delta":
            block = data.get("delta")
            wanted_type = "text-delta"
        elif life == "content-block-start" or block_finish:
            block = data.get("content", data.get("content_block"))
            wanted_type = "text"
        else:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if not isinstance(block, dict):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if block.get("type") in _UNSENT_BLOCKS:
            message.record(
                data.get("index", 0), "", kind="thinking", replace=False, finished=block_finish
            )
            return []
        if block.get("type") != wanted_type:
            return await self._tool_event(event, data, message, block)
        text = block.get("text")
        if not isinstance(text, str):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        message.record(
            data.get("index", 0), text, replace=life != "content-block-delta", finished=block_finish
        )
        if self.buffered_bytes > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        suffix = await self._release(message, final=False)
        return [self._delta(event, message.identity, suffix)] if suffix else []

    async def _tool_event(
        self,
        event: StoredProtocolEvent,
        data: Mapping[str, Any],
        message: _Message,
        block: dict[str, Any],
    ) -> list[StoredProtocolEvent]:
        life = data["event"]
        index = data.get("index", 0)
        delta = life == "content-block-delta"
        safe: dict[str, Any] = dict(await checked_tool_block(self.policy, block, delta=delta))
        if (
            self.policy.surface == "web_chat"
            and life == "content-block-finish"
            and isinstance(block.get("args"), dict)
        ):
            safe["args"] = await checked_json(self.policy, block["args"], direction="egress")
        message.record(
            index, "", kind="tool", replace=False, finished=life == "content-block-finish"
        )
        if delta and not (safe.keys() - {"type"}):
            return []
        key = "delta" if delta else "content"
        return [
            {
                **event,
                "data": {"event": life, "index": index, "id": message.identity, key: safe},
            }
        ]

    async def _plain_message(
        self, event: StoredProtocolEvent, data: Mapping[str, Any]
    ) -> list[StoredProtocolEvent]:
        identity = await self._identity(event, data)
        if identity in self._messages or identity in self._closed:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        content = data.get("content")
        tools = {
            call["id"]: call
            for call in await checked_message_tool_calls(
                self.policy, data.get("tool_calls", []), room_tools=self._room_tools
            )
        }
        if isinstance(content, list):
            if len(content) > _MAX_BLOCKS:
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            parts: list[str] = []
            size = 0
            for block in content:
                if isinstance(block, str):
                    part = block
                elif isinstance(block, dict) and block.get("type") == "text":
                    part = block.get("text")
                elif isinstance(block, dict) and block.get("type") in THINKING_BLOCKS:
                    continue
                elif isinstance(block, dict) and block.get("type") == "tool_use":
                    known = tools.get(block.get("id") or "")
                    if known is None or known["name"] != block.get("name"):
                        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                    continue
                elif isinstance(block, dict) and block.get("type") in {
                    "tool_call",
                    "server_tool_call",
                }:
                    checked = await checked_tool_block(self.policy, block)
                    call = {"id": checked["id"], "name": checked["name"]}
                    if tools.setdefault(call["id"], call) != call:
                        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                    continue
                else:
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                if not isinstance(part, str):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                size += _size(part)
                if size > MAX_QUEUE_INPUT_BYTES:
                    raise GateRejected(GateReason.LIMIT_EXCEEDED)
                parts.append(part)
            content = "".join(parts)
        if not isinstance(content, str) or data.get("invalid_tool_calls"):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        _size(content)
        finished = data.get("response_metadata")
        if (
            self.policy.surface == "room_text"
            and tools
            and isinstance(finished, Mapping)
            and limit_in_metadata(finished)
        ):
            content, tools = "", {}
        safe = await checked_prefix(self.policy, content, "", final=True)
        result: dict[str, Any] = {"type": "ai", "id": identity, "content": safe}
        if tools:
            result["tool_calls"] = list(tools.values())
            if self.policy.surface == "web_chat":
                for raw in data.get("tool_calls", []):
                    if isinstance(raw.get("args"), dict):
                        tools[raw["id"]]["args"] = await checked_json(
                            self.policy, raw["args"], direction="egress"
                        )
        result.update(await checked_usage_fields(self.policy, data))
        self._close(identity)
        return [{**event, "data": result}]

    async def _release(self, message: _Message, *, final: bool) -> str:
        loop = asyncio.get_running_loop()
        if message.size and message.timer is None:
            message.timer = loop.call_later(_PENDING_SECONDS, self._expire)
        due = message.size - message.last_check_size >= _FIRST_CHECK_BYTES and (
            loop.time() - message.last_check_time >= 1
        )
        if not final and message.size < message.next_check and not due:
            return ""
        checked = await checked_prefix(
            self.policy, message.cumulative(final=final), message.released, final=final
        )
        if self._failure is not None:
            raise GateRejected(self._failure)
        suffix = checked[len(message.released) :]
        message.released = checked
        interval = min(_MAX_CHECK_INTERVAL_BYTES, max(_FIRST_CHECK_BYTES, message.size // 4))
        message.next_check = message.size + interval
        message.last_check_size = message.size
        message.last_check_time = loop.time()
        if suffix and message.timer is not None:
            message.timer.cancel()
            message.timer = None
            if not final:
                message.timer = loop.call_later(_PENDING_SECONDS, self._expire)
        return suffix

    @staticmethod
    def _delta(event: StoredProtocolEvent, message_id: str, text: str) -> StoredProtocolEvent:
        return {
            **event,
            "data": {
                "event": "content-block-delta",
                "index": 0,
                "id": message_id,
                "delta": {"type": "text-delta", "text": text},
            },
        }
