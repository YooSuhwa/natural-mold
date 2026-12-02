"""Recheck ambiguous graph input IDs against the current worker's immutable web receipts."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy


@dataclass(slots=True)
class _InputOrigin:
    tenant_id: UUID
    prove: Callable[[UUID], Awaitable[bool]]
    verified: set[UUID] = field(default_factory=set)


_origin: ContextVar[_InputOrigin | None] = ContextVar("historical_web_input_origin", default=None)


@contextmanager
def historical_input_scope(
    prove: Callable[[UUID], Awaitable[bool]], *, tenant_id: UUID
) -> Iterator[None]:
    token = _origin.set(_InputOrigin(tenant_id, prove))
    try:
        yield
    finally:
        _origin.reset(token)


async def checked_history_input_id(policy: GatePolicy, value: str, *, direction: Direction) -> str:
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    try:
        return await inspect_text(policy, value, identifier=True, direction=direction)
    except GateRejected as rejection:
        origin = _origin.get()
        if (
            rejection.reason != GateReason.POLICY_BLOCKED
            or origin is None
            or origin.tenant_id != policy.tenant_id
        ):
            raise
        try:
            ident = UUID(value)
        except ValueError:
            raise rejection from None
        if str(ident) != value or ident.version != 5:
            raise
        if ident not in origin.verified:
            if not await origin.prove(ident):
                raise
            origin.verified.add(ident)
    # A receipt proves the graph ID's origin, not an exemption from mandatory company rules.
    return await inspect_text(policy, value, identifier="server", direction=direction)
