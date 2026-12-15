"""Requester-only controls for an untargeted post before its first assignment."""

from typing import Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.schemas.room_command_base import RoomCommandBase
from app.services.room_work_command_scope import stale


class RoomCloseRequest(RoomCommandBase):
    operation: Literal["room_close_request"]
    task_id: UUID = Field(alias="taskId")
    decision: Literal["dismiss", "cancel"]


async def pending_request(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, task_id: UUID
) -> RoomRequest:
    await authorize_room(db, actor, room_id, "can_request", authz=authz)
    request = await db.scalar(
        select(RoomRequest)
        .join(RoomTask, RoomTask.request_id == RoomRequest.id)
        .where(
            RoomTask.id == task_id,
            RoomTask.room_id == room_id,
            RoomTask.initial_room_agent_id.is_(None),
            ~select(RoomPeerDelegation.id)
            .where(RoomPeerDelegation.child_task_id == RoomTask.id)
            .exists(),
            RoomRequest.room_id == room_id,
            RoomRequest.org_id == actor.org_id,
            RoomRequest.tenant_id == actor.tenant_id,
            RoomRequest.requester_user_id == actor.user_id,
        )
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise room_not_found()
    post = await require_room_work_audience(
        db, actor, room_id, RoomPostAudience(request.message_id), authz=authz
    )
    if post.member_period_id != request.member_period_id:
        raise room_not_found()
    return request


async def close_request(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomCloseRequest,
) -> dict[str, object]:
    request = await pending_request(db, actor, authz, room_id, command.task_id)
    if request.plan_state is not None and request.plan_state != "stopped":
        raise stale()
    if request.routing_disposition in ("dismissed", "canceled") or await db.scalar(
        select(RoomAssignment.id).where(RoomAssignment.task_id == command.task_id).limit(1)
    ):
        raise stale()
    request.routing_disposition = "dismissed" if command.decision == "dismiss" else "canceled"
    return {"requestId": str(request.id), "taskId": str(command.task_id)}
