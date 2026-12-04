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
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment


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


def peer_review_slot(peer: RoomPeerDelegation, interrupt_id: str) -> PendingInterrupt:
    """Bind the opaque inbox decision to one target and its admitted question."""
    name = "ask_room_agent"
    return PendingInterrupt(
        interrupt_id,
        {
            "action_requests": [
                {
                    "name": name,
                    "args": {
                        "receipt": str(peer.id),
                        "target": str(peer.target_agent_id),
                        "argument": peer.argument_digest,
                    },
                }
            ],
            "review_configs": [{"action_name": name, "allowed_decisions": ["approve", "reject"]}],
        },
    )


async def requester_approved_peer(
    db: AsyncSession, peer: RoomPeerDelegation, requester: UUID
) -> bool:
    from app.approvals.service import args_digest
    from app.models.room_work_wait import RoomQuestionWait

    wait = await db.get(RoomQuestionWait, peer.id)
    if wait is None or wait.kind != "peer_reply" or wait.run_id != peer.parent_run_id:
        return False
    row = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.run_id == peer.parent_run_id,
            ApprovalRequest.interrupt_id == wait.interrupt_id,
            ApprovalRequest.room_assignment_id == peer.parent_assignment_id,
            ApprovalRequest.conversation_id == wait.conversation_id,
            ApprovalRequest.tenant_id == peer.tenant_id,
            ApprovalRequest.org_id == peer.org_id,
            ApprovalRequest.source == "room",
            ApprovalRequest.decider_user_id == requester,
            ApprovalRequest.subject_user_id == requester,
            ApprovalRequest.requester_user_id == requester,
            ApprovalRequest.decided_by == requester,
            ApprovalRequest.status == "approved",
            ApprovalRequest.args_digest
            == args_digest(peer_review_slot(peer, wait.interrupt_id).payload),
        )
    )
    return row is not None and row.decisions == ["approve"] and row.namespace == []


async def apply_peer_decision(
    db: AsyncSession,
    context: RoomExecutionContext,
    assignment: RoomAssignment,
    approval: ApprovalRequest,
    *,
    enabled: bool,
) -> None:
    from app.approvals.room_waits import cancel_assignment_approvals
    from app.approvals.service import aware, now
    from app.authz.conversation_agent_checks import current_authz
    from app.authz.room_access import room_not_found
    from app.models.room_work import RoomRequest
    from app.models.room_work_wait import RoomQuestionWait
    from app.services.room_peer_child import checked_peer_source

    wait = await db.scalar(
        select(RoomQuestionWait)
        .where(
            RoomQuestionWait.run_id == context.run_id,
            RoomQuestionWait.assignment_id == assignment.id,
            RoomQuestionWait.interrupt_id == approval.interrupt_id,
            RoomQuestionWait.target_user_id == context.user_id,
            RoomQuestionWait.kind == "peer_reply",
            RoomQuestionWait.status == "pending",
        )
        .with_for_update()
    )
    if wait is None:
        raise room_not_found()
    peer = await db.get_one(RoomPeerDelegation, wait.id, with_for_update=True)
    if peer.status != "approval" or peer.child_task_id is not None:
        raise room_not_found()
    if approval.status == "approved":
        if aware(wait.expires_at) <= now() or not await requester_approved_peer(
            db, peer, context.user_id
        ):
            raise room_not_found()
        request = await db.get_one(RoomRequest, context.request_id)
        await checked_peer_source(
            db, context, peer, assignment, request, context.conversation_id, current_authz()
        )
        peer.status = "accepted"
        assignment.wait_reason = "peer_reply" if enabled else "held"
        assignment.hold_reason = None if enabled else "peer_reply"
    elif approval.status in ("rejected", "expired"):
        peer.status = "closed"
        assignment.status = "rejected" if approval.status == "rejected" else "failed"
        outcome = "approval_rejected" if approval.status == "rejected" else "approval_expired"
        assignment.outcome = outcome
        assignment.wait_reason = assignment.hold_reason = None
        assignment.force_new_conversation = True
        await cancel_assignment_approvals(db, assignment.id, reason=outcome)
    else:
        raise room_not_found()
    await db.flush()
