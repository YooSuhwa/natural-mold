"""Recheck ambiguous graph input IDs against the current worker's immutable web receipts."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import (
    inspect_text,
    is_private_egress_identifier,
    local_scan_scope,
)
from app.conversation_gate.policy import Direction, GatePolicy


@dataclass(slots=True)
class _InputOrigin:
    tenant_id: UUID
    prove: Callable[[UUID], Awaitable[bool]] | None
    verified: set[UUID] = field(default_factory=set)


_origin: ContextVar[_InputOrigin | None] = ContextVar("historical_web_input_origin", default=None)


@contextmanager
def historical_input_scope(
    prove: Callable[[UUID], Awaitable[bool]], *, tenant_id: UUID
) -> Iterator[None]:
    origin = _InputOrigin(tenant_id, prove)
    token = _origin.set(origin)
    try:
        with local_scan_scope(tenant_id):
            yield
    finally:
        origin.prove = None
        origin.verified.clear()
        _origin.reset(token)


_delegated: ContextVar[bool] = ContextVar("delegated_input", default=False)


@contextmanager
def delegated_input_scope(delegated: bool = True) -> Iterator[None]:
    """Read a team member's messages, whose random IDs the server gives and no client sends."""
    token = _delegated.set(delegated)
    try:
        yield
    finally:
        _delegated.reset(token)


async def checked_history_input_id(policy: GatePolicy, value: str, *, direction: Direction) -> str:
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    try:
        return await inspect_text(
            policy, value, identifier="server" if _delegated.get() else True, direction=direction
        )
    except GateRejected as rejection:
        origin = _origin.get()
        if (
            rejection.reason != GateReason.POLICY_BLOCKED
            or origin is None
            or origin.prove is None
            or origin.tenant_id != policy.tenant_id
        ):
            raise
        try:
            ident = UUID(value)
        except ValueError:
            raise rejection from None
        if str(ident) != value or not (
            ident.version == 5 or (ident.version == 4 and policy.surface == "web_chat")
        ):
            raise
        if ident not in origin.verified:
            if not await origin.prove(ident) or origin.prove is None:
                raise
            origin.verified.add(ident)
        checked = await inspect_text(policy, value, identifier="server", direction=direction)
        if origin.prove is None:
            raise
        return checked
