"""Check where a team member's graph runs and what it keeps to prove an instruction was read."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.message_tools import check_reference_ids
from app.conversation_gate.policy import GatePolicy

_MAX_INSTRUCTIONS = 512
_MAX_DEPTH = 16
_STEP = re.compile(r"(?:tools|model):[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def is_graph_step(value: str) -> bool:
    """A node name and the digest LangGraph gave its task: nothing a person or model wrote."""
    return all(map(_STEP.fullmatch, value.split("|")))


def child_namespace(value: Any) -> list[str]:
    """Where a team member runs: the ``task`` calls above it, from the agent down."""
    if (
        type(value) is not list
        or len(value) > _MAX_DEPTH
        or not all(
            isinstance(part, str) and part.startswith("tools:") and _STEP.fullmatch(part)
            for part in value
        )
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return value


def _uuid(value: Any) -> str:
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    return value


async def checked_child_receipt(
    policy: GatePolicy, value: Any, run_id: str | None
) -> dict[str, Any]:
    """Only server identities of this run: the child, its call, and what each reply had read."""
    if type(value) is not dict or value.keys() != {"child", "run", "tool", "outputs"}:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    outputs = value["outputs"]
    if type(outputs) is not dict or run_id is None or value["run"] != run_id:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    await check_reference_ids(policy, {value["tool"]: None, **outputs})
    checked: dict[str, list[str]] = {}
    for reply, read in outputs.items():
        if type(read) is not list or len(read) > _MAX_INSTRUCTIONS:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        checked[reply] = [_uuid(item) for item in read]
    return {
        "child": _uuid(value["child"]),
        "run": _uuid(run_id),
        "tool": value["tool"],
        "outputs": checked,
    }
