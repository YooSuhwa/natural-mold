"""Authenticate a native peer wait without projecting its private receipt into a prompt."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from langgraph.types import Interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.service import PendingInterrupt
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation


@dataclass(frozen=True, slots=True, kw_only=True)
class RoomNativePeerWait(PendingInterrupt):
    receipt_id: UUID = field(repr=False)


def peer_wait_receipt(value: object) -> UUID | None:
    if (
        not isinstance(value, dict)
        or value.keys() != {"type", "receipt_id"}
        or value["type"] != "room_peer_wait"
        or not isinstance(value["receipt_id"], str)
    ):
        return None
    try:
        receipt = UUID(value["receipt_id"])
    except ValueError:
        return None
    return receipt if str(receipt) == value["receipt_id"] else None


def from_native_peer(
    ident: str,
    normalized: Mapping[str, object],
    namespace: Sequence[str],
    native: object,
    task_id: str,
) -> RoomNativePeerWait | None:
    receipt = peer_wait_receipt(native)
    if (
        receipt is None
        or namespace
        or normalized != {"type": "room_peer_wait"}
        or ident != Interrupt.from_ns(None, f"tools:{task_id}").id
    ):
        return None
    return RoomNativePeerWait(ident, normalized, (), receipt_id=receipt)


async def peer_wait_reason(
    db: AsyncSession, context: RoomExecutionContext, cell: RoomNativePeerWait
) -> Literal["peer_approval", "peer_reply"] | None:
    if context.control_version != ROOM_CONTROL_VERSION or context.run_id is None:
        return None
    peer = RoomPeerDelegation
    status = await db.scalar(
        select(peer.status)
        .join(ConversationRun, ConversationRun.id == peer.parent_run_id)
        .where(
            peer.id == cell.receipt_id,
            peer.tenant_id == context.tenant_id,
            peer.org_id == context.org_id,
            peer.room_id == context.room_id,
            peer.request_id == context.request_id,
            peer.parent_task_id == context.task_id,
            peer.parent_assignment_id == context.assignment_id,
            peer.parent_run_id == context.run_id,
            peer.owner_generation == ConversationRun.owner_generation,
            ConversationRun.interrupt_id == cell.interrupt_id,
            ConversationRun.conversation_id == context.conversation_id,
        )
    )
    if status == "approval":
        return "peer_approval"
    if status in ("accepted", "waiting"):
        return "peer_reply"
    return None
