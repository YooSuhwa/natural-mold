"""Deliver one authorized child result to the exact native wait that requested it."""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service
from app.approvals.room_native_peer import RoomNativePeerWait
from app.approvals.room_questions import _identity as wait_identity
from app.approvals.room_questions import _slot_digest as slot_digest
from app.approvals.room_recording import room_checkpoint_interrupts
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    room_context_for_run,
    room_execution_preflight_current,
    room_preflight_authz,
)
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_question_fields import MAX_QUESTION_CHARS
from app.conversation_gate.stream_text import checked_message_text
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondEntry
from app.security.ag_ui_delivery_envelope import admit_private_delivery
from app.services.room_peer_child import checked_peer_source
from app.services.room_result_grade import latest_room_result_run
from app.services.room_result_projection import authorize_result_preview_source


async def _result(
    db: AsyncSession,
    context: RoomExecutionContext,
    peer: RoomPeerDelegation,
    result_id: UUID,
    authz: AuthzService,
) -> str:
    if (
        context.access != "execute"
        or not room_execution_preflight_current(db, context)
        or (
            context.tenant_id,
            context.org_id,
            context.room_id,
            context.request_id,
            context.task_id,
            context.assignment_id,
        )
        != (
            peer.tenant_id,
            peer.org_id,
            peer.room_id,
            peer.request_id,
            peer.parent_task_id,
            peer.parent_assignment_id,
        )
        or peer.child_assignment_id is None
    ):
        raise room_not_found()
    parent = await db.get_one(RoomAssignment, context.assignment_id)
    request = await db.get_one(RoomRequest, context.request_id)
    _, policy, _ = await checked_peer_source(
        db, context, peer, parent, request, context.conversation_id, authz
    )
    source, child, _, _ = await authorize_result_preview_source(
        db, context, peer.room_id, peer.child_assignment_id, result_id, authz=authz
    )
    if (
        not child.is_current
        or child.status != "completed"
        or child.hold_reason
        or child.task_id != peer.child_task_id
        or child.room_agent_id != peer.target_roster_id
        or child.agent_id != peer.target_agent_id
        or not await latest_room_result_run(db, child, source.run_id)
    ):
        raise room_not_found()
    if (
        room_policy_semantic_digest(policy) != peer.policy_digest
        or source.policy_semantic_digest != peer.policy_digest
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await db.refresh(source, attribute_names=["body"])
    body = source.body
    if (
        not body.strip()
        or len(body) > MAX_QUESTION_CHARS
        or await checked_message_text(policy, body, direction="ingress") != body
    ):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return body


async def record_child_reply(
    db: AsyncSession, actor: OrgContext, peer_id: UUID, result_id: UUID, *, authz: AuthzService
) -> bool:
    scope = select(RoomPeerDelegation).where(
        RoomPeerDelegation.id == peer_id,
        RoomPeerDelegation.tenant_id == actor.tenant_id,
        RoomPeerDelegation.org_id == actor.org_id,
    )
    room_id = await db.scalar(scope.with_only_columns(RoomPeerDelegation.room_id))
    if room_id is None:
        return False
    await lock_room_command(db, actor, room_id)
    peer = await db.scalar(scope.with_for_update().execution_options(populate_existing=True))
    if peer is None or peer.status != "waiting":
        return False
    context = await room_context_for_run(db, peer.parent_run_id, actor=actor, authz=authz)
    parent = await db.get_one(RoomAssignment, context.assignment_id, with_for_update=True)
    run = await db.get_one(ConversationRun, peer.parent_run_id)
    wait = await db.get(RoomQuestionWait, peer.id, with_for_update=True)
    if (
        not parent.is_current
        or parent.status != "waiting"
        or parent.wait_reason != "peer_reply"
        or parent.hold_reason
        or wait is None
        or wait.kind != "peer_reply"
        or wait.status != "pending"
        or run.status != "interrupted"
        or run.cancel_requested_at
        or wait.run_id != run.id
        or wait.interrupt_id != run.interrupt_id
        or wait.target_user_id != actor.user_id
        or wait.assignment_id != parent.id
        or service.aware(wait.expires_at) <= service.now()
        or not await latest_room_result_run(db, parent, run.id)
    ):
        return False
    slots = await room_checkpoint_interrupts(db, run, context)
    if (
        len(slots) != 1
        or not isinstance(slot := slots[0], RoomNativePeerWait)
        or slot.receipt_id != peer.id
        or slot.interrupt_id != wait.interrupt_id
    ):
        return False
    body = await _result(db, context, peer, result_id, authz)
    decision = {
        "type": "room_peer_reply",
        "slot": slot_digest(slot),
        "result_id": str(result_id),
        "digest": recovery_digest(
            actor.tenant_id, "room-peer-reply", [str(peer.id), str(result_id), body]
        ),
    }
    wait.answer_encrypted = await admit_private_delivery(db, wait_identity(wait), decision)
    now = service.now()
    if now >= service.aware(wait.expires_at):
        raise room_not_found()
    wait.status, wait.decided_at = "answered", now
    peer.reply_result_id = result_id
    peer.status = "replied"
    parent.queued_at, parent.queue_priority = now, 1
    parent.status, parent.wait_reason = "queued", "turn"
    await db.flush()
    return True


async def verified_reply_entry(
    db: AsyncSession,
    context: RoomExecutionContext,
    wait: RoomQuestionWait,
    slot: service.PendingInterrupt,
    decision: Mapping[str, object],
) -> InputRespondEntry:
    if (
        not isinstance(slot, RoomNativePeerWait)
        or wait.kind != "peer_reply"
        or slot.receipt_id != wait.id
        or slot.interrupt_id != wait.interrupt_id
        or wait.target_user_id != context.user_id
        or wait.assignment_id != context.assignment_id
        or decision.keys() != {"type", "slot", "result_id", "digest"}
        or decision["type"] != "room_peer_reply"
        or decision["slot"] != slot_digest(slot)
        or not isinstance(result := decision["result_id"], str)
    ):
        raise room_not_found()
    try:
        result_id = UUID(result)
    except ValueError:
        raise room_not_found() from None
    peer = await db.get_one(RoomPeerDelegation, wait.id)
    if peer.parent_run_id != wait.run_id or not (
        (wait.status == "answered" and context.run_id == wait.run_id and peer.status == "replied")
        or (
            wait.status == "resumed"
            and wait.resumed_run_id == context.run_id
            and peer.status == "delivered"
        )
    ):
        raise room_not_found()
    body = await _result(db, context, peer, result_id, room_preflight_authz(db, context))
    digest = recovery_digest(
        context.tenant_id, "room-peer-reply", [str(peer.id), str(result_id), body]
    )
    if digest != decision["digest"]:
        raise room_not_found()
    return InputRespondEntry(
        interrupt_id=slot.interrupt_id,
        namespace=[],
        response={
            "room_peer_reply": str(result_id),
            "digest": digest,
        },
    )


async def replaying_peer_wait(
    db: AsyncSession,
    context: RoomExecutionContext,
    target_id: UUID,
    question: str,
    call_id: str,
) -> UUID | None:
    """A replay can consume only the tool call paused by the predecessor of this run."""
    import hashlib

    if context.run_id is None:
        raise room_not_found()
    peer = await db.scalar(
        select(RoomPeerDelegation)
        .join(RoomQuestionWait, RoomQuestionWait.id == RoomPeerDelegation.id)
        .where(
            RoomQuestionWait.resumed_run_id == context.run_id,
            RoomQuestionWait.assignment_id == context.assignment_id,
            RoomQuestionWait.kind == "peer_reply",
            RoomQuestionWait.status == "resumed",
            RoomPeerDelegation.parent_assignment_id == context.assignment_id,
            RoomPeerDelegation.parent_run_id == RoomQuestionWait.run_id,
            RoomPeerDelegation.status == "delivered",
            RoomPeerDelegation.call_digest == hashlib.sha256(call_id.encode("ascii")).hexdigest(),
        )
    )
    if peer is None:
        return None
    if target_id != peer.target_agent_id or peer.argument_digest != recovery_digest(
        context.tenant_id, "room-peer-question", [str(target_id), question]
    ):
        raise room_not_found()
    return peer.id


async def read_worker_peer_reply(
    db: AsyncSession,
    context: RoomExecutionContext,
    receipt_id: UUID,
    pointer: object,
    authz: AuthzService,
) -> str:
    from app.authz.organization_execution_gateway import acquire_execution_proof
    from app.authz.room_execution_scope import recheck_room_execution
    from app.chat_recovery.fence import current_run_fence
    from app.conversation_gate.room_model_supplements import lock_room_dispatch_owner
    from app.conversation_gate.room_peer_fields import peer_reply_pointer

    result_id, expected = peer_reply_pointer(pointer)
    await recheck_room_execution(db, context, authz=authz, before_tool=True)
    await acquire_execution_proof(db, context)
    run = await lock_room_dispatch_owner(db, context, current_run_fence())
    wait = await db.get_one(RoomQuestionWait, receipt_id)
    peer = await db.get_one(RoomPeerDelegation, receipt_id)
    if (
        run.cancel_requested_at
        or run.source != "resume"
        or run.parent_run_id != peer.parent_run_id
        or peer.status != "delivered"
        or wait.status != "resumed"
        or wait.kind != "peer_reply"
        or wait.resumed_run_id != run.id
        or wait.run_id != run.parent_run_id
        or wait.assignment_id != context.assignment_id
        or wait.target_user_id != context.user_id
    ):
        raise room_not_found()
    body = await _result(db, context, peer, result_id, authz)
    if (
        recovery_digest(
            context.tenant_id, "room-peer-reply", [str(receipt_id), str(result_id), body]
        )
        != expected
    ):
        raise room_not_found()
    return body
