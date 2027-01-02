"""Inspect web chat text while retaining typed references and tool routing identities."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import (
    inspect_text,
    is_private_egress_identifier,
    server_random_uuid,
)
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.publication_children import CHILD_ID
from app.conversation_gate.stream_text import checked_message_text
from app.schemas.chat_resource_context import FrozenChatResourceContext


@dataclass(frozen=True, slots=True)
class Informs:
    """A part that only informs the person. What cannot be shown of it is left out, and the
    rest goes on. ``read`` gives the text to check, or ``None`` for a value of another form."""

    read: Callable[[str], str | None] = str

    async def shown(self, policy: GatePolicy, value: object, direction: Direction) -> bool:
        text = self.read(value) if isinstance(value, str) else None
        if text is None:
            return value is None
        try:
            return await checked_message_text(policy, text, direction=direction) == text
        except GateRejected as refused:
            if refused.reason is not GateReason.POLICY_BLOCKED:
                raise
            return False


type ServerIds = Mapping[str, ServerIds | Informs | Callable[[object], bool]]
"""Where only the server writes a value: a rule for its form, or a mapping that leads to it."""

NO_IDS: Final[ServerIds] = {}


async def checked_json(
    policy: GatePolicy,
    value: Any,
    *,
    direction: Direction,
    depth: int = 0,
    ids: ServerIds = NO_IDS,
    own_chat: bool = False,
) -> Any:
    """Never rewrite a schema key or silently turn an unknown object into text."""
    if depth > 20:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    if isinstance(value, str):
        return await checked_message_text(policy, value, direction=direction, own_chat=own_chat)
    if value is None or type(value) in (int, bool) or type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, list):
        return [
            await checked_json(
                policy, item, direction=direction, depth=depth + 1, ids=ids, own_chat=own_chat
            )
            for item in value
        ]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await inspect_text(policy, key, identifier="runtime", direction=direction)
            slot = ids.get(key, NO_IDS)
            if isinstance(slot, Informs):
                if await slot.shown(policy, item, direction):
                    result[key] = item
                continue
            if callable(slot):
                if slot(item):
                    result[key] = item
                    continue
                slot = NO_IDS
            result[key] = await checked_json(
                policy, item, direction=direction, depth=depth + 1, ids=slot, own_chat=own_chat
            )
        return result
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


async def checked_references(
    policy: GatePolicy, frozen: FrozenChatResourceContext, *, direction: Direction = "ingress"
) -> dict[str, Any]:
    data = frozen.model_dump(mode="json")
    for item in data["resources"]:
        for key in (
            "label",
            "resolved_label",
            "quote",
            "comment",
            "text",
            "edit_hint",
            "annotations",
        ):
            item[key] = await checked_json(policy, item[key], direction=direction)
        for key in ("message_id", "mime_type", "working_branch"):
            if item[key] is not None:
                await inspect_text(policy, item[key], identifier="scoped", direction=direction)
    return FrozenChatResourceContext.model_validate(data).model_dump(mode="json")


async def checked_uploads(
    policy: GatePolicy, refs: Any, direction: Direction
) -> list[dict[str, Any]]:
    if not isinstance(refs, list) or len(refs) > 512:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    result = []
    for ref in refs:
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        try:
            if str(UUID(ref["id"])) != ref["id"]:
                raise ValueError
        except ValueError:
            raise GateRejected(GateReason.INVALID_ADMISSION) from None
        clean = {"id": ref["id"]}
        for key, value in ref.items():
            if key == "id":
                continue
            if (
                key in {"content_sha256", "approved_block", "annotation_scope"}
                and isinstance(value, str)
                and re.fullmatch("[a-f0-9]{64}", value)
            ):
                clean[key] = value
            elif key in {"filename", "edit_hint"} and isinstance(value, str):
                clean[key] = await checked_message_text(policy, value, direction=direction)
            elif key in {
                "mime_type",
                "form",
                "document_kind",
                "working_branch",
                "annotation_scope",
            } and isinstance(value, str):
                clean[key] = await inspect_text(
                    policy, value, identifier="scoped", direction=direction
                )
            elif (
                key == "working_generation"
                and isinstance(value, str)
                and re.fullmatch(r"[1-9][0-9]*", value)
            ):
                clean[key] = value
            elif key in {"source_id", "source_conversation", "edit_target_id"} and isinstance(
                value, str
            ):
                try:
                    if str(UUID(value)) != value:
                        raise ValueError
                except ValueError:
                    raise GateRejected(GateReason.INVALID_ADMISSION) from None
                clean[key] = value
            else:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        result.append(clean)
    return result


async def checked_call(policy: GatePolicy, call: Any, names: set[str]) -> Any:
    from app.conversation_gate.message_tools import checked_message_tool_calls

    [identity] = await checked_message_tool_calls(policy, [call])
    if identity["name"] not in names or not isinstance(call.get("args"), dict):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return {
        **identity,
        "type": "tool_call",
        "args": await checked_json(policy, call["args"], direction="egress"),
    }


async def checked_web_channel(policy: GatePolicy, key: str, value: Any, names: set[str]) -> Any:
    from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
    from langgraph.types import Interrupt, Send

    if key == TASKS:
        if type(value) is list and len(value) <= 256:
            return [await checked_web_channel(policy, key, item, names) for item in value]
        if (
            type(value) is Send
            and value.node == "tools"
            and value.timeout is None
            and type(value.arg) is list
            and len(value.arg) == 1
        ):
            return Send("tools", [await checked_call(policy, value.arg[0], names)])
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if key == INTERRUPT and type(value) in (tuple, list) and len(value) <= 256:
        items = []
        for item in value:
            if (
                type(item) is not Interrupt
                or item.response_schema is not None
                or not re.fullmatch("[0-9a-f]{32}", item.id)
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            shown = await checked_json(
                policy, item.value, direction="egress", ids=card_values(item.value)
            )
            items.append(Interrupt(value=shown, id=item.id))
        return items
    if key == RESUME and isinstance(value, list):
        return await checked_json(policy, value, direction="ingress")
    if key in ("todos", "files", "hitl_edited_tool_calls") and isinstance(value, (list, dict)):
        return await checked_json(policy, value, direction="egress")
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def is_graph_interrupt_id(value: object) -> bool:
    """Only for the graph's own interrupt slot, never user or model identifiers."""
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value)) and _shown(value)


def _is_child_id(value: object) -> bool:
    return isinstance(value, str) and bool(CHILD_ID.fullmatch(value)) and _shown(value)


def _is_record_id(value: object) -> bool:
    return isinstance(value, str) and server_random_uuid(value) and _shown(value)


def _shown(value: str) -> bool:
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return True


_SCOPES: Final = re.compile(r"[A-Za-z0-9._:/-]{1,256}(?: [A-Za-z0-9._:/-]{1,256}){0,63}")


def _is_origin(value: object) -> bool:
    """Where an approved call goes. A path, a query or an account is no part of it."""
    from app.tool_gateway.approval_targets import public_destination

    return isinstance(value, str) and public_destination(value) == value and _shown(value)


def _scope_text(value: str) -> str | None:
    """A permission can be named by an address, which is no address of the person's."""
    return re.sub("https?://", "", value) if _SCOPES.fullmatch(value) else None


_SCOPE: Final = Informs(_scope_text)
_APPROVAL: Final[ServerIds] = {
    "action_requests": {"destination": _is_origin, "account_label": Informs()}
}
_CONNECTION_IDS: Final[ServerIds] = {
    "auth_request_id": is_graph_interrupt_id,
    "items": {
        "resource_id": _is_record_id,
        "credential_id": _is_record_id,
        "connect": {"profile_id": _is_record_id, "scope": _SCOPE},
        "connection": {
            "resource": {"id": _is_record_id},
            "connect": {
                "credential_id": _is_record_id,
                "profile_id": _is_record_id,
                "scope": _SCOPE,
            },
        },
    },
}

_CONNECTION_PROBLEM: Final[ServerIds] = {
    "connection_guard": NO_IDS,
    "mcp_auth_error": {
        "server_id": _is_record_id,
        "credential_id": _is_record_id,
        "interrupt": _CONNECTION_IDS,
    },
}


def card_values(request: object) -> ServerIds:
    """What the server wrote on a card. A hash or random id can look like a phone number, and a
    card cannot act on a masked one."""
    asks = isinstance(request, Mapping) and request.get("type") == "auth_required"
    return _CONNECTION_IDS if asks else _APPROVAL


async def checked_connection_problem(policy: GatePolicy, artifact: object) -> Any:
    """What a tool result keeps for its connection card. Nothing else of an artifact stays."""
    if not isinstance(artifact, Mapping):
        return None
    kept = {key: artifact[key] for key in _CONNECTION_PROBLEM if key in artifact}
    return await checked_json(policy, kept, direction="egress", ids=_CONNECTION_PROBLEM) or None


async def checked_interrupt(policy: GatePolicy, raw: Any) -> dict[str, Any]:
    """Recheck an authorized public approval without changing the ids an answer needs."""
    from ag_ui.core import Interrupt
    from pydantic import ValidationError

    from app.agent_runtime.ag_ui_v1_interrupt_payload import ANSWER_SCHEMA_URI

    try:
        item = Interrupt.model_validate(raw)
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if not item.id or len(item.id) > 200:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    data = item.model_dump(
        mode="json", by_alias=True, exclude_none=True, include=set(Interrupt.model_fields)
    )
    if is_graph_interrupt_id(item.id):
        data.pop("id")
    schema = data.get("responseSchema")
    fixed_dialect = (
        item.reason in ("moldy.tool_approval", "moldy.ask_user", "moldy.auth_required")
        and isinstance(schema, dict)
        and schema.get("$schema") == ANSWER_SCHEMA_URI
    )
    if fixed_dialect:
        data["responseSchema"].pop("$schema")
    asked = (data.get("metadata") or {}).get("moldy")
    ids: ServerIds = {
        "subagentRunId": _is_child_id,
        "metadata": {"moldy": card_values(asked)},
    }
    checked = await checked_json(policy, data, direction="egress", ids=ids)
    if fixed_dialect:
        checked["responseSchema"]["$schema"] = ANSWER_SCHEMA_URI
    if checked.get("id", item.id) != item.id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return {**checked, "id": item.id}
