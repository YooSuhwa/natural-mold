"""Publish the protected chat after the reader's scoped AG-UI projection."""

from __future__ import annotations

import asyncio
import re
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id
from app.agent_runtime.ag_ui_v1_activity_payloads import canonical_uuid, public_usage
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_saved_id, saved_input_uuid
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication_children import PublicationChildren
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_USAGE_COUNTS = (
    "inputTokens",
    "outputTokens",
    "totalTokens",
    "reasoningTokens",
    "cachedInputTokens",
    "cacheWriteInputTokens",
)
_PENDING_SECONDS = 30.0
_ACTIVITY_ID = re.compile(r"moldy-activity-[0-9a-f]{64}")


@dataclass(slots=True)
class _Message:
    progressive: bool
    released: bool = False
    parts: list[str] = field(default_factory=list)
    size: int = 0
    timer: asyncio.TimerHandle | None = None


class RecipientPublication:
    """Only a matching storage pin proves delta boundaries safe for progressive release."""

    def __init__(self, policy: GatePolicy, *, physical_id: str | None, public_id: str) -> None:
        self.policy = policy
        self.physical_id = physical_id
        self.public_id = public_id
        self._children = PublicationChildren(policy)
        self._messages: dict[tuple[str | None, str], _Message] = {}
        self._visible_ids: set[tuple[str | None, str]] = set()
        self._pending_bytes = 0
        self._failure: GateReason | None = None

    def discard(self, reason: GateReason) -> None:
        for message in self._messages.values():
            if message.timer:
                message.timer.cancel()
        self._messages.clear()
        self._pending_bytes = 0
        self._failure = reason

    def check_pending(self) -> None:
        if self._failure:
            raise GateRejected(self._failure)

    @staticmethod
    def _expire(reference: Callable[[], RecipientPublication | None]) -> None:
        if publication := reference():
            publication.discard(GateReason.TIMEOUT)

    async def _identifier(self, value: object, *, runtime: bool = False) -> str:
        if not isinstance(value, str) or not 0 < len(value) <= 200:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if runtime:
            return await checked_saved_id(self.policy, value, direction="egress")
        if saved_input_uuid(self.policy, value):
            return value
        return await inspect_text(self.policy, value, identifier=True, direction="egress")

    async def publish(
        self, frame: dict[str, Any], *, checked_row: bool, discard_pending: bool
    ) -> list[dict[str, Any]]:
        self.check_pending()
        kind = frame["type"]
        owner = frame.get("subagentRunId")
        if kind.startswith(("TOOL_CALL_", "SUBAGENT_")):
            return await self._children.project(frame)
        if owner is not None and not self._children.active(owner):
            return []
        if kind == "RUN_STARTED":
            if frame["runId"] != self.physical_id:
                await self._identifier(frame["runId"])
            result = {
                "type": kind,
                "threadId": frame["threadId"],
                "runId": frame["runId"],
                "protocolVersion": "1.0",
            }
            if "parentRunId" in frame:
                result["parentRunId"] = await self._identifier(frame["parentRunId"])
            return [result]
        if kind in {"RUN_FINISHED", "RUN_ERROR"}:
            return [await self._terminal(frame)]
        if kind in {"TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"}:
            visible = await self._text(frame, checked_row, discard_pending)
        elif (
            kind == "ACTIVITY_SNAPSHOT"
            and frame.get("activityType") == "moldy.file_event"
            and self.policy.surface == "web_chat"
            and owner is None
        ):
            payload = frame.get("content")
            if not isinstance(payload, dict):
                return []
            artifact = canonical_uuid(payload.get("id"))
            version = canonical_uuid(payload.get("version_id"))
            op = payload.get("op")
            if not artifact or not version or op not in ("created", "updated", "deleted", "failed"):
                return []
            mid = public_activity_message_id(self.public_id, None, "file_event", artifact)
            if frame.get("messageId") != mid:
                return []
            for value in (artifact, version):
                await inspect_text(self.policy, value, identifier="scoped", direction="egress")
            return [
                {
                    "type": kind,
                    "activityType": "moldy.file_event",
                    "messageId": mid,
                    "content": {"id": artifact, "version_id": version, "op": op},
                }
            ]
        elif kind == "ACTIVITY_SNAPSHOT" and frame.get("activityType") == "moldy.ui_data":
            from app.conversation_gate.main_visuals import checked_visual

            content = frame.get("content")
            parent = content.get("public_message_id") if isinstance(content, dict) else None
            if (
                not checked_row
                or owner is not None
                or not isinstance(parent, str)
                or (None, parent) not in self._visible_ids
            ):
                return []
            mid = frame.get("messageId")
            if not isinstance(mid, str):
                return []
            chart = await checked_visual(
                self.policy, mid, content, run_id=self.public_id, parent=parent
            )
            return (
                [
                    {
                        "type": kind,
                        "activityType": "moldy.ui_data",
                        "messageId": mid,
                        "content": chart,
                    }
                ]
                if chart
                else []
            )
        elif kind == "ACTIVITY_SNAPSHOT" and frame.get("activityType") == "moldy.usage":
            visible = self._usage_card(frame)
        else:
            return []
        if owner is not None:
            for item in visible:
                item["subagentRunId"] = owner
        return visible

    async def _text(
        self, frame: dict[str, Any], checked_row: bool, discard_pending: bool
    ) -> list[dict[str, Any]]:
        kind, mid = frame["type"], frame["messageId"]
        key = (frame.get("subagentRunId"), mid)
        if kind == "TEXT_MESSAGE_START":
            if frame.get("role") != "assistant" or key in self._visible_ids:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await self._identifier(mid, runtime=True)
            self._messages[key] = _Message(progressive=checked_row)
            self._visible_ids.add(key)
            return [{"type": kind, "messageId": mid, "role": "assistant"}]
        message = self._messages.get(key)
        if message is None:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if kind == "TEXT_MESSAGE_CONTENT":
            delta = frame["delta"]
            if discard_pending:
                return []
            if message.progressive and checked_row:
                safe = await inspect_text(self.policy, delta, direction="egress")
                message.released = True
                return [{"type": kind, "messageId": mid, "delta": safe}]
            if message.released:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            message.progressive = False
            if len(delta) > MAX_QUEUE_INPUT_BYTES:
                self.discard(GateReason.LIMIT_EXCEEDED)
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            try:
                size = len(delta.encode("utf-8"))
            except UnicodeError:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
            if self._pending_bytes + size > MAX_QUEUE_INPUT_BYTES:
                self.discard(GateReason.LIMIT_EXCEEDED)
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            if message.timer is None:
                message.timer = asyncio.get_running_loop().call_later(
                    _PENDING_SECONDS, self._expire, weakref.ref(self)
                )
            self._pending_bytes += size
            message.size += size
            message.parts.append(delta)
            return []
        del self._messages[key]
        self._pending_bytes -= message.size
        if message.timer:
            message.timer.cancel()
        result = []
        if message.parts and not discard_pending:
            safe = await inspect_text(self.policy, "".join(message.parts), direction="egress")
            result.append({"type": "TEXT_MESSAGE_CONTENT", "messageId": mid, "delta": safe})
        result.append({"type": kind, "messageId": mid})
        return result

    def _usage_card(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        content, mid = frame["content"], frame["messageId"]
        if not isinstance(content, dict) or not _ACTIVITY_ID.fullmatch(mid):
            return []
        usage = public_usage(content)
        if usage is None:
            return []
        for key in ("assistant_msg_id", "public_message_id"):
            if key in content:
                if (frame.get("subagentRunId"), content[key]) not in self._visible_ids:
                    return []
                usage[key] = content[key]
        if "run_id" in content:
            if content["run_id"] != self.public_id:
                return []
            usage["run_id"] = self.public_id
        return [
            {
                "type": "ACTIVITY_SNAPSHOT",
                "messageId": mid,
                "activityType": "moldy.usage",
                "content": usage,
            }
        ]

    async def _terminal(self, frame: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any]
        if frame["type"] == "RUN_ERROR":
            result = {key: frame[key] for key in ("type", "code", "message")}
        elif (
            self.policy.surface == "web_chat"
            and frame.get("outcome", {}).get("type") == "interrupt"
        ):
            from app.conversation_gate.web_content import checked_interrupt

            items = frame["outcome"].get("interrupts")
            if not isinstance(items, list) or not 1 <= len(items) <= 256:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            result = {key: frame[key] for key in ("type", "threadId", "runId")}
            result["outcome"] = {
                "type": "interrupt",
                "interrupts": [await checked_interrupt(self.policy, item) for item in items],
            }
        elif frame.get("outcome", {}).get("type") in {"success", "cancelled"}:
            result = {key: frame[key] for key in ("type", "threadId", "runId")}
            result["outcome"] = {"type": frame["outcome"]["type"]}
        else:
            result = {
                "type": "RUN_ERROR",
                "code": "pending_input_unavailable",
                "message": "The pending request could not be restored.",
            }
        usage = []
        for row in frame.get("usage", []):
            metrics = {
                key: row[key]
                for key in _USAGE_COUNTS
                if type(row.get(key)) is int and 0 <= row[key] <= 2**53 - 1
            }
            if not metrics:
                continue
            for key in ("model", "provider"):
                if key in row:
                    try:
                        metrics[key] = await self._identifier(row[key])
                    except GateRejected as exc:
                        if exc.reason != GateReason.POLICY_BLOCKED:
                            raise
            usage.append(metrics)
        if usage:
            result["usage"] = usage
        return result
