"""Requester consent which authorizes a later attempt on a room task."""

from uuid import UUID

from sqlalchemy import Select, select

from app.models.room_work_command import RoomWorkCommand


def authorizing_command_query(
    *,
    org_id: UUID,
    tenant_id: UUID,
    room_id: UUID,
    request_id: UUID,
    task_id: UUID,
    requester_id: UUID,
    agent_id: UUID,
    previous_id: UUID | None,
    result_id: UUID,
) -> Select[tuple[RoomWorkCommand]]:
    return select(RoomWorkCommand).where(
        RoomWorkCommand.org_id == org_id,
        RoomWorkCommand.tenant_id == tenant_id,
        RoomWorkCommand.room_id == room_id,
        RoomWorkCommand.request_id == request_id,
        RoomWorkCommand.task_id == task_id,
        RoomWorkCommand.actor_user_id == requester_id,
        RoomWorkCommand.target_agent_id == agent_id,
        RoomWorkCommand.expected_assignment_id == previous_id,
        RoomWorkCommand.result_assignment_id == result_id,
        RoomWorkCommand.operation.in_(
            ("reassign", "retry", "followup", "confirm_proposal", "confirm_retry")
        ),
        RoomWorkCommand.status == "applied",
    )
