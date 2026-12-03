"""Database evidence for an original requester feeding a room assignment."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, or_, select

from app.authz.org_context import OrgContext
from app.authz.room_membership import confirmed_periods
from app.authz.scoping import org_scoped, private_scope_predicate
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room import Room, RoomMemberPeriod
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery


def confirmed_work_period(actor: OrgContext, room_id: UUID) -> Select[tuple[UUID]]:
    return (
        confirmed_periods(actor.tenant_id, actor.org_id, room_id, datetime.now(UTC))
        .with_only_columns(RoomMemberPeriod.id)
        .where(RoomMemberPeriod.user_id == actor.user_id)
    )


def room_execution_period(
    actor: OrgContext, room_id: UUID, *, multiplayer: bool
) -> Select[tuple[UUID]]:
    """Single-owner periods come from local membership. Shared periods require ACL confirmation."""
    if multiplayer:
        return confirmed_work_period(actor, room_id)
    stamp = datetime.now(UTC)
    owner = org_scoped(select(Room.id), Room, actor).where(
        Room.id == room_id, Room.user_id == actor.user_id, Room.deleted_at.is_(None)
    )
    return select(RoomMemberPeriod.id).where(
        private_scope_predicate(RoomMemberPeriod, actor),
        RoomMemberPeriod.room_id == room_id,
        RoomMemberPeriod.joined_at <= stamp,
        RoomMemberPeriod.ended_at.is_(None),
        or_(RoomMemberPeriod.valid_until.is_(None), RoomMemberPeriod.valid_until > stamp),
        owner.exists(),
    )


def claimed_room_input_source(
    request: RoomRequest, assignment: RoomAssignment, run: ConversationRun, input_id: UUID
) -> Select[tuple[str]]:
    """Only a claimed requester input tied to this delivery or paused parent can count."""
    query = select(ConversationRunInput.source).where(
        ConversationRunInput.id == input_id,
        ConversationRunInput.status == "claimed",
        ConversationRunInput.run_id == run.id,
        ConversationRunInput.conversation_id == run.conversation_id,
        ConversationRunInput.user_id == request.requester_user_id,
    )
    if run.source == "resume":
        query = query.where(
            select(RoomAssignmentRun.id)
            .where(
                RoomAssignmentRun.run_id == run.parent_run_id,
                RoomAssignmentRun.conversation_id == run.conversation_id,
                RoomAssignmentRun.assignment_id == assignment.id,
            )
            .exists()
        )
    else:
        query = query.join(RoomDelivery, RoomDelivery.input_id == ConversationRunInput.id).where(
            RoomDelivery.assignment_id == assignment.id,
            RoomDelivery.binding_id == assignment.binding_id,
            RoomDelivery.status == "accepted",
        )
    return query
