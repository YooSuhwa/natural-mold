from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from app.agent_runtime import event_names
from app.agent_runtime.memory_event_projection import memory_event_from_tool_result
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_custom_protocol_event
from app.agent_runtime.skill_validation_projection import (
    skill_validation_event_from_tool_result,
)
from app.agent_runtime.ui_data_projection import ui_data_from_tool_result
from app.config import settings

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.agent_runtime.streaming import ArtifactEventRecorder


def _nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


type _CallKey = tuple[str, str, tuple[str, ...], str]


def _call_key(event: StoredProtocolEvent, call: str) -> _CallKey:
    return event["thread_id"], event["run_id"], tuple(event["namespace"]), call


def _failed(data: Mapping[str, Any]) -> bool:
    return data.get("status") == "error" or data.get("event") == "tool-error"


class ToolResultIndex:
    """Match starts and finishes in either order within one stream and namespace."""

    def __init__(self) -> None:
        self._starts: dict[_CallKey, str | None] = {}
        self._early: dict[_CallKey, StoredProtocolEvent] = {}
        self._ended: set[_CallKey] = set()
        self._awaiting_text: dict[_CallKey, str] = {}

    async def collect(
        self,
        event: StoredProtocolEvent,
        *,
        artifact_recorder: ArtifactEventRecorder | None,
        next_seq: int,
        repeated_phase: bool = False,
    ) -> tuple[list[StoredProtocolEvent], int]:
        source = None if repeated_phase else self.resolve(event)
        if source is None and not self._awaiting_text:
            return [], next_seq
        result = _tool_result(source or event)
        if result is None:
            return [], next_seq
        name, call, output = result
        if call:
            key = _call_key(event, call)
            failed = _failed((source or event)["data"])
            if source is None:
                if failed or not output or self._awaiting_text.get(key) != name:
                    return [], next_seq
                del self._awaiting_text[key]
                artifact_recorder = None
            elif not failed and not output:
                self._awaiting_text[key] = name
        return await collect_protocol_side_effect_events(
            source or event, artifact_recorder=artifact_recorder, next_seq=next_seq
        )

    async def registered_files(
        self, event: StoredProtocolEvent, recorder: ArtifactEventRecorder
    ) -> list[dict[str, object]]:
        if event["namespace"]:
            return []
        source = self.resolve(event)
        if source is None or _failed(source["data"]):
            return []
        tool = _tool_result(source)
        if not tool or not tool[1]:
            return []
        return await recorder.collect_after_tool_result(tool_name=tool[0], tool_call_id=tool[1])

    def resolve(self, event: StoredProtocolEvent) -> StoredProtocolEvent | None:
        data = event["data"]
        if event["method"] != "tools" or not isinstance(data, Mapping):
            return None
        call = _nonempty_str(data.get("tool_call_id")) or _nonempty_str(data.get("id"))
        if not call:
            return event
        key = _call_key(event, call)
        if key in self._ended:
            return None
        name = _tool_name(data)
        phase = data.get("event")
        if phase == "tool-started":
            if name:
                finish = self._early.pop(key, None)
                if finish is not None:
                    self._ended.add(key)
                    return {**finish, "data": {**finish["data"], "tool_name": name}}
                previous = self._starts.setdefault(key, name)
                if previous != name:
                    self._starts[key] = None
            return None
        if phase not in ("tool-finished", "tool-error") and data.get("status") not in (
            "complete",
            "completed",
            "error",
        ):
            return None
        if not name and key not in self._starts:
            self._early.setdefault(key, event)
            return None
        self._early.pop(key, None)
        self._ended.add(key)
        original = self._starts.pop(key, name)
        if not original or (name and name != original):
            return None
        return event if name else {**event, "data": {**data, "tool_name": original}}


def _tool_name(data: Mapping[str, Any]) -> str | None:
    return (
        _nonempty_str(data.get("tool_name"))
        or _nonempty_str(data.get("name"))
        or _nonempty_str(data.get("tool"))
    )


def _tool_result(event: StoredProtocolEvent) -> tuple[str, str | None, str | None] | None:
    if event["method"] != "tools" or not isinstance(event["data"], Mapping):
        return None

    data = event["data"]
    event_name = _nonempty_str(data.get("event"))
    status = _nonempty_str(data.get("status"))
    if event_name not in {"tool-finished", "tool-error"} and status not in {
        "complete",
        "completed",
        "error",
    }:
        return None

    tool_name = _tool_name(data)
    if tool_name is None:
        return None
    tool_call_id = _nonempty_str(data.get("tool_call_id")) or _nonempty_str(data.get("id"))
    output = (
        _nonempty_str(data.get("output"))
        or _nonempty_str(data.get("result"))
        or _nonempty_str(data.get("content"))
    )
    return tool_name, tool_call_id, output


def _artifact_protocol_event(
    source_event: StoredProtocolEvent,
    *,
    payload: dict[str, Any],
    seq: int,
    index: int,
) -> StoredProtocolEvent:
    event_id = f"{source_event['id']}:artifact:{index}"
    return stored_custom_protocol_event(
        run_id=source_event["run_id"],
        thread_id=source_event["thread_id"],
        seq=seq,
        name="file_event",
        payload=payload,
        namespace=source_event["namespace"],
        event_id=event_id,
        id=event_id,
        timestamp=source_event["timestamp"],
    )


def _memory_protocol_event(
    source_event: StoredProtocolEvent,
    *,
    event_name: str,
    payload: dict[str, Any],
    seq: int,
) -> StoredProtocolEvent:
    event_id = f"{source_event['id']}:memory:{event_name}"
    return stored_custom_protocol_event(
        run_id=source_event["run_id"],
        thread_id=source_event["thread_id"],
        seq=seq,
        name=event_name,
        payload=payload,
        namespace=source_event["namespace"],
        event_id=event_id,
        id=event_id,
        timestamp=source_event["timestamp"],
    )


def _ui_data_protocol_event(
    source_event: StoredProtocolEvent,
    *,
    payload: dict[str, Any],
    seq: int,
    index: int,
) -> StoredProtocolEvent:
    event_id = f"{source_event['id']}:ui_data:{index}"
    return stored_custom_protocol_event(
        run_id=source_event["run_id"],
        thread_id=source_event["thread_id"],
        seq=seq,
        name="ui_data",
        payload=payload,
        namespace=source_event["namespace"],
        event_id=event_id,
        id=event_id,
        timestamp=source_event["timestamp"],
    )


async def prepare_artifact_recorder(
    artifact_recorder: ArtifactEventRecorder | None,
    *,
    run_id: str,
) -> ArtifactEventRecorder | None:
    if artifact_recorder is None:
        return None
    try:
        await artifact_recorder.prepare()
    except Exception:
        logger.exception("artifact recorder prepare failed (run_id=%s)", run_id)
        return None
    return artifact_recorder


async def _collect_artifact_events(
    source_event: StoredProtocolEvent,
    *,
    tool_name: str,
    tool_call_id: str | None,
    artifact_recorder: ArtifactEventRecorder,
    next_seq: int,
) -> tuple[list[StoredProtocolEvent], int]:
    try:
        payloads = await artifact_recorder.collect_after_tool_result(
            tool_name=tool_name,
            tool_call_id=tool_call_id,
        )
    except Exception:
        logger.exception(
            "artifact recorder collect failed (run_id=%s, tool=%s)",
            source_event["run_id"],
            tool_name,
        )
        failure_id = f"{source_event['id']}:artifact:failed"
        failure = stored_custom_protocol_event(
            run_id=source_event["run_id"],
            thread_id=source_event["thread_id"],
            seq=next_seq + 1,
            name="file_registration_failed",
            payload={"run_id": source_event["run_id"]},
            namespace=source_event["namespace"],
            id=failure_id,
            event_id=failure_id,
            timestamp=source_event["timestamp"],
        )
        return [failure], next_seq + 1

    emitted: list[StoredProtocolEvent] = []
    seq = next_seq
    for index, payload in enumerate(payloads):
        seq += 1
        emitted.append(
            _artifact_protocol_event(
                source_event,
                payload=dict(payload),
                seq=seq,
                index=index,
            )
        )
    return emitted, seq


def _collect_ui_data_events(
    source_event: StoredProtocolEvent,
    *,
    tool_name: str,
    tool_call_id: str | None,
    output: str | None,
    next_seq: int,
) -> tuple[list[StoredProtocolEvent], int]:
    if output is None:
        return [], next_seq

    payloads = ui_data_from_tool_result(
        tool_name,
        output,
        tool_call_id=tool_call_id,
        demo_enabled=settings.e2e_scripted_model_enabled,
    )
    emitted: list[StoredProtocolEvent] = []
    seq = next_seq
    for index, payload in enumerate(payloads):
        payload["run_id"] = source_event["run_id"]
        seq += 1
        emitted.append(_ui_data_protocol_event(source_event, payload=payload, seq=seq, index=index))
    return emitted, seq


def _skill_validation_protocol_event(
    source_event: StoredProtocolEvent,
    *,
    payload: dict[str, Any],
    seq: int,
) -> StoredProtocolEvent:
    event_id = f"{source_event['id']}:skill_validation"
    return stored_custom_protocol_event(
        run_id=source_event["run_id"],
        thread_id=source_event["thread_id"],
        seq=seq,
        name=event_names.SKILL_VALIDATION,
        payload=payload,
        namespace=source_event["namespace"],
        event_id=event_id,
        id=event_id,
        timestamp=source_event["timestamp"],
    )


def _collect_skill_validation_event(
    source_event: StoredProtocolEvent,
    *,
    tool_name: str,
    output: str | None,
    next_seq: int,
) -> tuple[StoredProtocolEvent | None, int]:
    if output is None:
        return None, next_seq
    payload = skill_validation_event_from_tool_result(tool_name, output)
    if payload is None:
        return None, next_seq
    seq = next_seq + 1
    return (
        _skill_validation_protocol_event(source_event, payload=payload, seq=seq),
        seq,
    )


def _collect_memory_event(
    source_event: StoredProtocolEvent,
    *,
    tool_name: str,
    output: str | None,
    next_seq: int,
) -> tuple[StoredProtocolEvent | None, int]:
    if output is None:
        return None, next_seq

    memory_event = memory_event_from_tool_result(tool_name, output)
    if memory_event is None:
        return None, next_seq

    event_name, payload = memory_event
    data = source_event["data"]
    call = _nonempty_str(data.get("tool_call_id")) or _nonempty_str(data.get("id"))
    if call:
        payload["tool_call_id"] = call
    seq = next_seq + 1
    return (
        _memory_protocol_event(
            source_event,
            event_name=event_name,
            payload=payload,
            seq=seq,
        ),
        seq,
    )


async def collect_protocol_side_effect_events(
    event: StoredProtocolEvent,
    *,
    artifact_recorder: ArtifactEventRecorder | None,
    next_seq: int,
) -> tuple[list[StoredProtocolEvent], int]:
    tool_result = _tool_result(event)
    if tool_result is None:
        return [], next_seq

    tool_name, tool_call_id, output = tool_result
    seq = max(next_seq, event["seq"])
    emitted: list[StoredProtocolEvent] = []

    if artifact_recorder is not None and not _failed(event["data"]):
        artifact_events, seq = await _collect_artifact_events(
            event,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            artifact_recorder=artifact_recorder,
            next_seq=seq,
        )
        emitted.extend(artifact_events)

    memory_event, seq = _collect_memory_event(
        event,
        tool_name=tool_name,
        output=output,
        next_seq=seq,
    )
    if memory_event is not None:
        emitted.append(memory_event)

    ui_data_events, seq = _collect_ui_data_events(
        event,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        output=output,
        next_seq=seq,
    )
    emitted.extend(ui_data_events)

    skill_validation_event, seq = _collect_skill_validation_event(
        event,
        tool_name=tool_name,
        output=output,
        next_seq=seq,
    )
    if skill_validation_event is not None:
        emitted.append(skill_validation_event)

    return emitted, seq
