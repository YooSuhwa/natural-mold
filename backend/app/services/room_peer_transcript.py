"""Project the question and exact delivered reply for the current Room reader."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_peer_child import checked_peer_source
from app.services.room_result_projection import (
    authorize_result_preview,
    resolve_public_result_reply,
)
from app.services.room_timeline_scope import RoomTimelineScope


async def peer_transcript(
    db: AsyncSession,
    actor: OrgContext,
    owner: OrgContext,
    scope: RoomTimelineScope,
    parent: RoomAssignment,
    request: RoomRequest,
    peer_id: UUID,
    *,
    requester: bool,
) -> tuple[str | None, str | None]:
    peer = await db.get_one(RoomPeerDelegation, peer_id)
    if (peer.parent_assignment_id, peer.request_id, peer.room_id, peer.tenant_id, peer.org_id) != (
        parent.id,
        request.id,
        scope.room_id,
        actor.tenant_id,
        actor.org_id,
    ) or peer.policy_digest != room_policy_semantic_digest(scope.policy):
        return None, None
    question = None
    late = peer.status == "closed"
    if not late and (requester or (peer.public_question and peer.public_summary)):
        conversation = await db.scalar(
            select(ConversationRun.conversation_id).where(
                ConversationRun.id == peer.parent_run_id,
                ConversationRun.tenant_id == actor.tenant_id,
                ConversationRun.org_id == actor.org_id,
            )
        )
        if conversation is not None:
            try:
                _, _, body = await checked_peer_source(
                    db, owner, peer, parent, request, conversation, scope.authz
                )
                question = await checked_message_text(scope.policy, body, direction="egress")
            except AppError as error:
                if error.status not in (403, 404, 409, 422):
                    raise
                return None, None
    if peer.status not in ("delivered", "closed") or peer.child_assignment_id is None:
        return question, None
    source = select(RoomAssignmentResult.id).where(
        RoomAssignmentResult.assignment_id == peer.child_assignment_id,
        RoomAssignmentResult.request_id == request.id,
        RoomAssignmentResult.room_id == scope.room_id,
        RoomAssignmentResult.tenant_id == actor.tenant_id,
        RoomAssignmentResult.org_id == actor.org_id,
    )
    if late:
        if parent.is_current and parent.status not in (
            "failed",
            "rejected",
            "completed",
            "canceled",
        ):
            return None, None
        # The child can commit its result after the parent and its wait have already closed.
        # Resolve only the terminal physical turn of the same admitted child attempt.
        latest = (
            select(RoomAssignmentRun.run_id)
            .join(RoomAssignment, RoomAssignment.id == RoomAssignmentRun.assignment_id)
            .where(
                RoomAssignment.id == peer.child_assignment_id,
                RoomAssignment.task_id == peer.child_task_id,
                RoomAssignment.room_agent_id == peer.target_roster_id,
                RoomAssignment.agent_id == peer.target_agent_id,
                RoomAssignment.status == "completed",
                RoomAssignment.room_id == scope.room_id,
                RoomAssignment.request_id == request.id,
            )
            .order_by(RoomAssignmentRun.request_run_number.desc())
            .limit(1)
            .scalar_subquery()
        )
        source = source.where(RoomAssignmentResult.run_id == latest)
    else:
        source = source.where(RoomAssignmentResult.id == peer.reply_result_id)
    result_id = await db.scalar(source)
    if result_id is None:
        return question, None
    try:
        if requester:
            result, _, _, _ = await authorize_result_preview(
                db, actor, scope.room_id, peer.child_assignment_id, result_id, authz=scope.authz
            )
            reply = await checked_message_text(scope.policy, result.body, direction="egress")
        else:
            public = await resolve_public_result_reply(
                db, actor, scope.room_id, result_id, authz=scope.authz
            )
            reply = public.body if public is not None else None
    except AppError as error:
        if error.status not in (403, 404, 409, 422):
            raise
        reply = None
    return question, reply
