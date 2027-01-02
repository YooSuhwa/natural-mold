"""Share a physical chat receipt between the inline callback and the gateway.

LangChain omits run_manager from _astream. The start callback runs inline before
the first read. Child tasks (including cancellation-safe settlement) inherit the
same receipt, so a token callback never stages an earlier, differently priced bill.
"""

import re
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID, uuid5

from app.hooks.base import ModelCharge

from .contracts import Usage


@dataclass(slots=True)
class ChatReceipt:
    event_id: UUID
    active: bool = True
    gateway: bool = False
    charge: ModelCharge | None = None
    usage: Usage | None = None


_ANSWER = re.compile(r"lc_run--([\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12})(?:-(\d{1,3}))?")
_current: ContextVar[ChatReceipt | None] = ContextVar("chat_receipt", default=None)


def event_id(run_id: UUID, index: int = 0) -> UUID:
    return uuid5(run_id, f"moldy/spend/{index}")


def event_of_answer(message_id: str | None) -> UUID | None:
    """LangChain names an answer after its call, unless the provider names it."""
    named = _ANSWER.fullmatch(message_id or "")
    return event_id(UUID(named[1]), int(named[2] or 0)) if named else None


def start(run_id: UUID) -> ChatReceipt:
    key = event_id(run_id)
    if existing := for_event(key):
        return existing
    receipt = ChatReceipt(key)
    _current.set(receipt)
    return receipt


def current_event(run_id: UUID | None) -> UUID | None:
    if run_id is not None:
        return event_id(run_id)
    receipt = _current.get()
    return receipt.event_id if receipt and receipt.active else None


def for_event(key: UUID | None) -> ChatReceipt | None:
    receipt = _current.get()
    if receipt and receipt.active and receipt.event_id == key:
        return receipt
    return None
