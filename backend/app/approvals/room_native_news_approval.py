"""Carry the actual root approval task identity alongside the pending Room news action."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langgraph.types import Interrupt

from app.approvals.service import PendingInterrupt
from app.conversation_gate.room_news_approval import NEWS_APPROVAL_NODE, is_news_approval


@dataclass(frozen=True, slots=True, kw_only=True)
class NativeNewsApproval(PendingInterrupt):
    payload: Mapping[str, Any] = field(repr=False)
    task_id: str


def from_native_news_approval(
    ident: str,
    normalized: Mapping[str, Any],
    namespace: Sequence[str],
    native: object,
    task_id: str,
) -> NativeNewsApproval | None:
    try:
        if str(UUID(task_id)) != task_id:
            return None
    except (ValueError, TypeError, AttributeError):
        return None
    if (
        namespace
        or not isinstance(native, Mapping)
        or set(native) != {"action_requests", "review_configs"}
        or not is_news_approval(native)
        or normalized != {"interrupt_id": ident, **native}
        or ident != Interrupt.from_ns(value=None, ns=f"{NEWS_APPROVAL_NODE}:{task_id}").id
    ):
        return None
    return NativeNewsApproval(ident, namespace=(), payload=normalized, task_id=task_id)
