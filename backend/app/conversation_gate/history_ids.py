"""Recheck ambiguous graph input IDs against the current worker's immutable web receipts."""

import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from app.agent_runtime.message_ids import is_auto_message_id
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import (
    inspect_text,
    is_private_egress_identifier,
    local_scan_scope,
    server_random_uuid,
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


_ANSWER_ID: Final = re.compile(r"lc_run--([0-9a-f-]{36})(?:-[0-9]{1,3})?")


def _random_part(value: str, *, tool: bool) -> str | None:
    answer = _ANSWER_ID.fullmatch(value)
    ident = answer[1] if answer else value
    named_here = answer or tool or is_auto_message_id(value)
    return ident if named_here and server_random_uuid(ident) else None


async def checked_saved_id(
    policy: GatePolicy, value: str, *, direction: Direction, tool: bool = False
) -> str:
    """Check the ID of a saved answer, or with ``tool`` of a tool call or its result.

    A chat without protection keeps the random UUIDs that LangChain and LangGraph give, whatever
    their digits look like. No client sends them, so they are read as the server's own.
    """
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    if (ident := _random_part(value, tool=tool)) is not None:
        await inspect_text(policy, ident, identifier="server", direction=direction)
        return value
    return await inspect_text(policy, value, identifier="runtime", direction=direction)


async def checked_saved_reference(policy: GatePolicy, value: str, *, direction: Direction) -> str:
    """Check the ID of any saved message in a mark that another message carries."""
    if _random_part(value, tool=True) is None:
        return await checked_history_input_id(policy, value, direction=direction)
    return await checked_saved_id(policy, value, direction=direction, tool=True)


async def checked_history_input_id(policy: GatePolicy, value: str, *, direction: Direction) -> str:
    if is_private_egress_identifier(value):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    try:
        return await inspect_text(
            policy,
            value,
            identifier="server" if _delegated.get() or is_auto_message_id(value) else True,
            direction=direction,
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
