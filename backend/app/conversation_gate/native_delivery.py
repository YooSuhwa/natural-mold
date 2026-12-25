"""Check a normalized native event before the live and persisted projections diverge."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import datetime
from uuid import UUID

from app.agent_runtime.ag_ui_v1_activity_payloads import canonical_uuid
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_custom_protocol_event
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.conversation_gate.child_state import child_namespace, is_attempt_of, is_graph_step
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS, inspect_text
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.native_stream import NativeMessageGate
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import RoomControls
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_MODEL_NODE = re.compile(r"model:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _generated_cursor(event: StoredProtocolEvent) -> str | None:
    run_id = event["run_id"]
    if event["method"] == "lifecycle" and isinstance(event["data"], dict):
        status = event["data"].get("event")
        if status in ("running", "completed", "interrupted", "failed"):
            return f"{run_id}:lifecycle:{status}"
    if event["upstream_event_id"] is None and event["seq"] < 10**8:
        return f"{run_id}:protocol:{event['seq']:08d}"
    return None


async def _checked_identifier(
    policy: GatePolicy, value: str, run_id: str, *, checkpoint: bool = False
) -> None:
    if not value or len(value) > 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if redact_protocol_data("messages", value, redact_memory=False) != value:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    if is_graph_step(value):
        return
    suffix = value.removeprefix(run_id + ":")
    kind = "server" if checkpoint else "runtime"
    await inspect_text(policy, suffix, identifier=kind, direction="egress")


class NativeOutputGate:
    def __init__(
        self,
        policy: GatePolicy,
        *,
        run_id: str,
        thread_id: str,
        room_tools: RoomControls = frozenset(),
    ) -> None:
        self.policy = policy
        self._room_tools = room_tools
        self.run_id = run_id
        self.thread_id = thread_id
        self._messages: dict[tuple[str, ...], NativeMessageGate] = {}
        self._read_deadline: asyncio.Timeout | None = None
        self._expired = False

    def _expire(self) -> None:
        if not self._expired:
            self._expired = True
            if self._read_deadline is not None:
                self._read_deadline.reschedule(asyncio.get_running_loop().time())

    async def read_events[T](self, source: AsyncIterator[T]) -> AsyncIterator[T]:
        try:
            while not self._expired:
                async with asyncio.timeout(None) as deadline:
                    self._read_deadline = deadline
                    try:
                        item = await anext(source)
                    finally:
                        self._read_deadline = None
                if not self._expired:
                    yield item
        except StopAsyncIteration:
            if not self._expired:
                return
        except TimeoutError:
            if not self._expired:
                raise
        raise GateRejected(GateReason.TIMEOUT)

    def discard(self) -> None:
        for messages in self._messages.values():
            messages.discard()
        self._messages.clear()

    async def registered_file(self, payload: dict[str, object], seq: int) -> StoredProtocolEvent:
        artifact = canonical_uuid(payload.get("id"))
        version = canonical_uuid(payload.get("version_id"))
        op = payload.get("op")
        if (
            self._expired
            or self.policy.surface != "web_chat"
            or payload.get("run_id") != self.run_id
            or payload.get("conversation_id") != self.thread_id
            or not artifact
            or not version
            or op not in ("created", "updated", "deleted", "failed")
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        for identifier in (artifact, version):
            await inspect_text(self.policy, identifier, identifier="scoped", direction="egress")
        return stored_custom_protocol_event(
            run_id=self.run_id,
            thread_id=self.thread_id,
            seq=seq,
            name="file_event",
            payload={
                "id": artifact,
                "version_id": version,
                "op": op,
                "run_id": self.run_id,
                "conversation_id": self.thread_id,
            },
        )

    async def project(self, event: StoredProtocolEvent) -> list[StoredProtocolEvent]:
        try:
            async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
                checked = await self._project(event)
                if self._expired and not (
                    event["method"] == "error"
                    or event["method"] == "lifecycle"
                    and isinstance(event["data"], dict)
                    and event["data"].get("event") == "failed"
                ):
                    raise GateRejected(GateReason.TIMEOUT)
                from app.conversation_gate.main_visuals import project_visuals

                return await project_visuals(self.policy, event, checked)
        except TimeoutError:
            raise GateRejected(GateReason.TIMEOUT) from None

    async def _project(self, event: StoredProtocolEvent) -> list[StoredProtocolEvent]:
        if event.keys() != StoredProtocolEvent.__required_keys__:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if event["run_id"] != self.run_id or event["thread_id"] != self.thread_id:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if type(event["seq"]) is not int or not 0 <= event["seq"] < 2**63:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        timestamp = event["timestamp"]
        if timestamp is not None:
            if not isinstance(timestamp, str) or len(timestamp) > 40 or not timestamp.isascii():
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            if not (len(timestamp) == 13 and timestamp.isdecimal()):
                try:
                    parsed = datetime.fromisoformat(timestamp)
                except ValueError:
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
                event = {**event, "timestamp": parsed.isoformat()}
        namespace = event["namespace"]
        if (
            not isinstance(namespace, list)
            or len(namespace) > 16
            or any(not isinstance(part, str) for part in namespace)
            or not event["id"]
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if (
            event["method"] == "custom"
            and isinstance(event["data"], dict)
            and event["data"].get("name") == "moldy.run_steer"
        ):
            from app.agent_runtime.chat_steer_protocol import valid_stored_steer

            if (
                self.policy.surface != "web_chat"
                or not canonical_uuid(self.thread_id)
                or event["checkpoint_id"] is not None
                or event["checkpoint_ns"] is not None
                or not valid_stored_steer(
                    event, conversation_id=UUID(self.thread_id), run_id=self.run_id
                )
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await inspect_text(
                self.policy,
                event["data"]["payload"]["steer_id"],
                identifier="scoped",
                direction="egress",
            )
            return [event]
        coordinate = event["checkpoint_ns"]
        if (
            not namespace
            and event["method"] == "messages"
            and isinstance(coordinate, str)
            and _MODEL_NODE.fullmatch(coordinate)
        ):
            event = {**event, "checkpoint_ns": None}
        generated = _generated_cursor(event)
        identifiers = [event["checkpoint_id"], *namespace]
        identifiers.extend(
            value for value in (event["id"], event["upstream_event_id"]) if value != generated
        )
        if event["checkpoint_ns"] not in (None, ""):
            identifiers.append(event["checkpoint_ns"])
        seen: set[str] = set()
        for identifier in identifiers:
            if identifier is not None:
                if not isinstance(identifier, str):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                if identifier not in seen:
                    await _checked_identifier(
                        self.policy,
                        identifier,
                        self.run_id,
                        checkpoint=identifier == event["checkpoint_id"],
                    )
                    seen.add(identifier)
        scope = tuple(namespace)
        if event["method"] == "messages":
            messages = self._messages.get(scope)
            if messages is None:
                if len(self._messages) >= 32:
                    raise GateRejected(GateReason.LIMIT_EXCEEDED)
                self._messages[scope] = messages = NativeMessageGate(
                    self.policy,
                    on_timeout=self._expire,
                    room_tools=self._room_tools if not scope else frozenset(),
                )
            projected = await messages.project(event)
            if (
                sum(active.buffered_bytes for active in self._messages.values())
                > MAX_QUEUE_INPUT_BYTES
                or sum(active.identity_count for active in self._messages.values()) > 1024
            ):
                self.discard()
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            return projected
        flushed: list[StoredProtocolEvent] = []
        if event["method"] == "lifecycle" and isinstance(event["data"], dict):
            ended = scope or tuple(child_namespace(event["data"].get("namespace") or []))
            scopes = [
                open_scope
                for open_scope in self._messages
                if not ended or open_scope == ended or is_attempt_of(open_scope, ended)
            ]
            if event["data"].get("event") in ("completed", "failed", "interrupted", "canceled"):
                for selected in scopes:
                    messages = self._messages[selected]
                    answered = not ended or selected == scopes[-1]
                    if event["data"]["event"] == "completed" and answered:
                        flushed.extend(await messages.flush_legacy(event))
                        messages.finish()
                    else:
                        messages.discard()
                    if selected:
                        del self._messages[selected]
        return [
            *flushed,
            *await protect_native_fields(
                event, self.policy, room_tools=self._room_tools if not scope else frozenset()
            ),
        ]
