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
    if requester or (peer.public_question and peer.public_summary):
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
    if (
        peer.status != "delivered"
        or peer.reply_result_id is None
        or peer.child_assignment_id is None
    ):
        return question, None
    result_id = await db.scalar(
        select(RoomAssignmentResult.id).where(
            RoomAssignmentResult.id == peer.reply_result_id,
            RoomAssignmentResult.assignment_id == peer.child_assignment_id,
            RoomAssignmentResult.request_id == request.id,
            RoomAssignmentResult.room_id == scope.room_id,
            RoomAssignmentResult.tenant_id == actor.tenant_id,
            RoomAssignmentResult.org_id == actor.org_id,
        )
    )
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
