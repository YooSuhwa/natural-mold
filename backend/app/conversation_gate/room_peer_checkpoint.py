"""Admit the writes of a single root Room peer call to its protected checkpoint."""

from collections.abc import Mapping
from typing import Any

from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Interrupt, Send

from app.approvals.room_native_peer import from_native_peer, peer_wait_receipt
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_peer_fields import (
    ROOM_PEER_TOOL,
    checked_peer_call,
    peer_reply_pointer,
)


def peer_channel(key: str, value: Any) -> bool:
    item = value[0] if type(value) in (tuple, list) and len(value) == 1 else value
    if key == INTERRUPT and isinstance(item, Interrupt):
        return isinstance(item.value, Mapping) and item.value.get("type") == "room_peer_wait"
    if key == RESUME and isinstance(item, Mapping):
        return "room_peer_reply" in item
    return (
        key == TASKS
        and type(item) is Send
        and isinstance(item.arg, list)
        and any(
            isinstance(call, Mapping) and call.get("name") == ROOM_PEER_TOOL for call in item.arg
        )
    )


async def checked_peer_channel(
    policy: GatePolicy, key: str, value: Any, task_id: str | None
) -> Any:
    if key == TASKS:
        group = type(value) is list and len(value) == 1
        item = value[0] if group else value
        if (
            type(item) is Send
            and item.node == "tools"
            and item.timeout is None
            and type(item.arg) is list
            and len(item.arg) == 1
            and isinstance(item.arg[0], dict)
        ):
            call = await checked_peer_call(policy, item.arg[0], direction="egress")
            safe = Send("tools", [call])
            return [safe] if group else safe
    elif key == INTERRUPT and type(value) in (tuple, list) and len(value) == 1:
        cell = value[0]
        if (
            type(cell) is Interrupt
            and cell.response_schema is None
            and peer_wait_receipt(cell.value) is not None
            and task_id is not None
            and from_native_peer(cell.id, {"type": "room_peer_wait"}, (), cell.value, task_id)
            is not None
        ):
            return [Interrupt(id=cell.id, value=dict(cell.value))]
    elif key == RESUME and type(value) is list and len(value) == 1:
        ident, digest = peer_reply_pointer(value[0])
        return [{"room_peer_reply": str(ident), "digest": digest}]
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
