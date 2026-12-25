"""Attach numeric results produced by the managed tool to a checked root reply."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from app.agent_runtime.ag_ui_v1_activities import public_activity_message_id
from app.agent_runtime.moldy_visuals import VisualRequest, project
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_custom_protocol_event
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy

if TYPE_CHECKING:
    from app.chat_recovery.fence import RunFence


@dataclass(slots=True)
class _Output:
    fence: RunFence
    results: dict[str, VisualRequest] = field(default_factory=dict)
    reply: str | None = None


_active: ContextVar[_Output | None] = ContextVar("managed_visuals", default=None)


@contextmanager
def visual_scope(fence: RunFence | None) -> Iterator[None]:
    state = (
        _Output(fence) if fence and fence.main_tool_owner and fence.contract_version == 1 else None
    )
    token = _active.set(state)
    try:
        yield
    finally:
        _active.reset(token)


def _key(request: VisualRequest) -> str:
    return "managed-visual-" + sha256(request.model_dump_json().encode()).hexdigest()


def remember(fence: RunFence, request: VisualRequest, result: dict) -> None:
    """Only a successful, owned invocation can enqueue the validated input."""
    state = _active.get()
    if state and state.fence is fence and result == request.model_dump(mode="json"):
        state.results[_key(request)] = request
        state.reply = None


def _payload(request: VisualRequest) -> dict[str, Any]:
    [item] = project(request.model_dump_json())
    kind = item.pop("ui_type")
    return {"schema_version": 1, "type": kind, "props": item}


async def _allowed(policy: GatePolicy, request: VisualRequest) -> bool:
    raw = request.model_dump_json()
    return await inspect_text(policy, raw, direction="egress") == raw


async def project_visuals(
    policy: GatePolicy, source: StoredProtocolEvent, checked: list[StoredProtocolEvent]
) -> list[StoredProtocolEvent]:
    state = _active.get()
    if (
        state is None
        or not state.results
        or policy.surface != "web_chat"
        or policy.tenant_id != state.fence.tenant.tenant_id
        or source["run_id"] != str(state.fence.run_id)
        or source["thread_id"] != str(state.fence.conversation_id)
        or source["namespace"]
    ):
        return checked
    for row in checked:
        data = row["data"]
        if row["method"] != "messages" or row["namespace"] or not isinstance(data, dict):
            continue
        delta = data.get("delta")
        text = delta.get("text") if isinstance(delta, dict) else data.get("content")
        if (
            isinstance(text, str)
            and text.strip()
            and not data.get("tool_calls")
            and isinstance(data.get("id"), str)
        ):
            state.reply = data["id"]
    if (
        source["method"] != "lifecycle"
        or not isinstance(source["data"], dict)
        or source["data"].get("namespace")
    ):
        return checked
    finish = source["data"].get("event")
    if finish in {"failed", "canceled", "interrupted"}:
        state.results.clear()
    if finish != "completed" or not state.reply:
        return checked
    emitted: list[StoredProtocolEvent] = []
    for key, request in state.results.items():
        if await _allowed(policy, request):
            emitted.append(
                stored_custom_protocol_event(
                    run_id=source["run_id"],
                    thread_id=source["thread_id"],
                    seq=source["seq"] + len(emitted),
                    event_id=key,
                    id=key,
                    name="ui_data",
                    payload={**_payload(request), "message_id": state.reply},
                )
            )
    state.results.clear()
    return [*checked[:-1], *emitted, *checked[-1:]]


def _request(content: dict[str, Any]) -> VisualRequest | None:
    props = content.get("props")
    if not isinstance(props, dict):
        return None
    if content.get("type") == "chart":
        values = {
            "kind": props.get("chartType"),
            "points": props.get("series"),
            "category": props.get("xLabel"),
            "unit": props.get("yLabel"),
        }
    elif content.get("type") == "data_table":
        columns = props.get("columns")
        if (
            not isinstance(columns, list)
            or len(columns) != 2
            or not all(isinstance(c, dict) for c in columns)
        ):
            return None
        values = {
            "kind": "table",
            "points": props.get("rows"),
            "category": columns[0].get("header"),
            "unit": columns[1].get("header"),
        }
    else:
        return None
    try:
        return VisualRequest.model_validate({**values, "title": props.get("title")})
    except ValidationError:
        return None


async def checked_visual(
    policy: GatePolicy, message_id: str, content: object, *, run_id: str, parent: str
) -> dict[str, Any] | None:
    """Rebuild the narrow numeric schema and re-check it for this reader."""
    if policy.surface != "web_chat" or not parent or not run_id or not isinstance(content, dict):
        return None
    request = _request(content)
    if not request or message_id != public_activity_message_id(
        run_id, None, "ui_data", _key(request)
    ):
        return None
    expected = {
        **_payload(request),
        "message_id": parent,
        "public_message_id": parent,
        "run_id": run_id,
    }
    if content != expected or not await _allowed(policy, request):
        return None
    return expected
