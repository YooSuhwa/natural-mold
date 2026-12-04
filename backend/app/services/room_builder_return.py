"""Resolve a private builder return against the task and the user's current Room access."""

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.schemas.builder import BuilderRoomReturn
from app.schemas.room_message_commands import RoomPost
from app.services.builder_session_service import get_session
from app.services.room_timeline_messages import routing_request_text
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_command_scope import stale


async def builder_target(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    task_id: UUID,
    *,
    origin_room: UUID | None = None,
    agent_id: UUID | None = None,
) -> BuilderRoomReturn:
    root = await db.scalar(
        select(RoomRequest)
        .join(RoomTask, RoomTask.request_id == RoomRequest.id)
        .where(
            RoomTask.id == task_id,
            RoomTask.initial_room_agent_id.is_(None),
            ~select(RoomPeerDelegation.id)
            .where(RoomPeerDelegation.child_task_id == RoomTask.id)
            .exists(),
            RoomTask.room_id == RoomRequest.room_id,
            RoomRequest.org_id == actor.org_id,
            RoomRequest.tenant_id == actor.tenant_id,
        )
    )
    if root is None or (origin_room is not None and root.room_id != origin_room):
        raise room_not_found()
    room = await authorize_room(db, actor, root.room_id, "can_manage_agents", authz=authz)
    grant = await require_room_work_audience(
        db, actor, room.id, RoomPostAudience(root.message_id), authz=authz
    )
    if root.requester_user_id == actor.user_id and grant.member_period_id != root.member_period_id:
        raise room_not_found()
    open_request = (
        room.archived_at is None
        and root.routing_disposition == "open"
        and not await db.scalar(
            select(RoomAssignment.id).where(RoomAssignment.task_id == task_id).limit(1)
        )
    )
    scope = await timeline_scope(db, actor, room_id=room.id, authz=authz)
    message = await routing_request_text(db, scope, root.message_id, root.input_version)
    open_request = open_request and message is not None
    if origin_room is not None and not open_request:
        raise stale()
    return BuilderRoomReturn(
        message_id=root.message_id,
        message=message,
        room_id=room.id,
        task_id=task_id,
        request_id=root.id,
        agent_id=agent_id,
        open=open_request,
        own_request=root.requester_user_id == actor.user_id,
    )


async def check_new_work_source(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, command: RoomPost
) -> None:
    if command.builder_return_session_id is None:
        raise room_not_found()
    session = await get_session(db, command.builder_return_session_id, actor)
    if (
        session is None
        or session.room_return_task_id is None
        or session.status != "completed"
        or session.agent_id is None
        or command.ids("agent") != (session.agent_id,)
        or command.client_request_id != uuid5(session.id, "create-own-room-work")
    ):
        raise room_not_found()
    target = await builder_target(db, actor, authz, session.room_return_task_id)
    if (
        target.room_id != room_id
        or target.own_request
        or target.message_id != command.reply_to_message_id
        or target.message != command.text
    ):
        raise room_not_found()
    if not target.open:
        raise stale()
