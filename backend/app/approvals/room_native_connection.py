"""Recognize a requester's connection prompt on its native, physical graph task."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langgraph.types import Interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.service import PendingInterrupt
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_execution_preflight_current
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.models.conversation_run import ConversationRun


@dataclass(frozen=True, slots=True, kw_only=True)
class RoomNativeConnection(PendingInterrupt):
    payload: Mapping[str, Any] = field(repr=False, kw_only=False)
    task_id: str
    credential_id: UUID = field(repr=False)
    attempt: int


def from_native_connection(
    ident: str,
    normalized: Mapping[str, object],
    namespace: Sequence[str],
    native: object,
    *,
    task_id: str,
    policy: GatePolicy,
) -> RoomNativeConnection | None:
    from app.conversation_gate.room_connection_checkpoint import checked_room_connection_slot

    if (
        namespace
        or not isinstance(native, dict)
        or normalized != {"interrupt_id": ident, **native}
        or type(normalized.get("attempt")) is not int
        or not isinstance(items := native.get("items"), list)
        or len(items) != 1
        or not isinstance(items[0], dict)
        or not isinstance(credential := items[0].get("credential_id"), str)
    ):
        return None
    try:
        checked = checked_room_connection_slot(
            policy,
            Interrupt(value=native, id=ident),
            credential_id=credential,
            guard_node=None,
            task_id=task_id,
        )
        credential_id = UUID(credential)
    except (GateRejected, ValueError):
        return None
    return RoomNativeConnection(
        ident,
        normalized,
        tuple(namespace),
        task_id=task_id,
        credential_id=credential_id,
        attempt=checked["attempt"],
    )


def product_connection(interrupt: PendingInterrupt) -> RoomNativeConnection:
    if not isinstance(interrupt, RoomNativeConnection):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return interrupt


async def require_product_connection(
    db: AsyncSession,
    context: RoomExecutionContext,
    run: ConversationRun,
    interrupt: PendingInterrupt,
    policy: GatePolicy,
) -> RoomNativeConnection:
    """Check the checkpoint and the current requester's authority for this exact credential."""
    from app.agent_runtime.room_news_connection import require_run_news_connection

    if (
        not room_execution_preflight_current(db, context)
        or policy.tenant_id != context.tenant_id
        or (run.tenant_id, run.org_id, run.agent_id, run.user_id, run.conversation_id)
        != (
            context.tenant_id,
            context.org_id,
            context.agent_id,
            context.user_id,
            context.conversation_id,
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    cell = product_connection(interrupt)
    native = {key: value for key, value in cell.payload.items() if key != "interrupt_id"}
    checked = from_native_connection(
        cell.interrupt_id, cell.payload, cell.namespace, native, task_id=cell.task_id, policy=policy
    )
    if checked != cell:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await require_run_news_connection(db, context, run, cell.credential_id)
    return cell
