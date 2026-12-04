"""Manage room lifecycle and publish the room's org/owner tuples in the same transaction."""

from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions, room_share_confirmation
from app.authz.execution_lock_cursor import ExecutionLockCursor
from app.authz.org_context import OrgContext
from app.authz.organization_execution_prefix import lock_execution_prefix, mark_org_writer
from app.authz.resource_lifecycle import (
    apply_lifecycle,
    on_resource_created,
    on_resource_deleted,
    projection_sessions,
)
from app.authz.room_access import (
    authorize_room,
    require_room_creation,
    room_not_found,
    room_permissions,
    rooms_multiplayer,
)
from app.authz.scoping import org_scoped
from app.authz.service import AuthzService
from app.exceptions import AppError, ConflictError
from app.models.room import Room
from app.schemas.room import (
    RoomAgentOut,
    RoomAgentRole,
    RoomCreateResult,
    RoomDetail,
    RoomGovernance,
    RoomLifecycle,
    RoomPage,
    RoomResponseMode,
)
from app.services import rooms_participants
from app.services.room_audit import record_room_event
from app.services.room_membership import reconcile_room_members


def require_writable(room: Room) -> None:
    if room.archived_at is not None:
        raise ConflictError("ROOM_ARCHIVED", "보관한 룸은 복원한 뒤 변경할 수 있습니다.")


async def detail(
    db: AsyncSession, context: OrgContext, room: Room, authz: AuthzService
) -> RoomDetail:
    from app.services.room_metadata_reads import room_detail

    return await room_detail(db, context, room, authz)


async def list_page(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    *,
    search: str | None,
    archived: bool,
    include_archived: bool,
    offset: int,
    limit: int,
    include_room_id: UUID | None,
    activity: bool = False,
    attention: bool = False,
) -> RoomPage:
    from app.services.room_metadata_reads import room_page

    page = await room_page(
        db,
        context,
        authz,
        search=search,
        archived=archived,
        include_archived=include_archived,
        offset=offset,
        limit=limit,
        include_room_id=include_room_id,
    )

    if activity or attention:
        from app.services.room_activity import with_room_activity

        page = await with_room_activity(
            db,
            context,
            authz,
            page,
            include_attention=attention and not archived and not search and offset == 0,
        )
    return page


def _creation_receipt(room: Room, context: OrgContext) -> RoomCreateResult:
    # A retry may find a room whose name or other content has since changed.
    # Until read authority is confirmed, acknowledge only the original creation.
    return RoomCreateResult(
        id=room.id,
        owner_user_id=context.user_id,
        created_at=room.created_at,
        updated_at=room.created_at,
        last_activity_at=room.created_at,
        name=None,
        purpose=None,
        archived_at=None,
        response_mode="mention_only",
        permissions=[],
        projection_status="pending",
    )


async def _creation_result(
    db: AsyncSession, context: OrgContext, authz: AuthzService, receipt: RoomCreateResult
) -> RoomCreateResult:
    try:
        if rooms_multiplayer(authz) and not await room_share_confirmation.confirm_room_owner(
            projection_sessions(),
            authz,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            room_id=receipt.id,
            user_id=context.user_id,
        ):
            return receipt
        room = await authorize_room(db, context, receipt.id, authz=authz)
        if room.user_id != context.user_id:
            raise room_not_found()
        view = await detail(db, context, room, authz)
        return RoomCreateResult(**view.model_dump(), projection_status="confirmed")
    except AppError as error:
        if error.code != "authz_unavailable":
            raise
        return receipt


async def create(
    db: AsyncSession, context: OrgContext, authz: AuthzService, request_id: UUID | None
) -> tuple[RoomCreateResult, bool]:
    mark_org_writer(db)
    await lock_execution_prefix(db, ExecutionLockCursor(), context)
    await require_room_creation(db, context, authz=authz)
    room_id = uuid4()
    if request_id is not None:
        # Scope a retried creation to its original actor and organization. A lost
        # response or delayed tuple projection must not create a second room.
        room_id = uuid5(context.org_id, f"room:{context.tenant_id}:{context.user_id}:{request_id}")
        previous = await db.scalar(
            org_scoped(select(Room), Room, context).where(Room.id == room_id)
        )
        if previous is not None:
            if previous.deleted_at is not None or previous.user_id != context.user_id:
                raise room_not_found()
            receipt = _creation_receipt(previous, context)
            await db.commit()
            return await _creation_result(db, context, authz, receipt), False
    room = Room(
        id=room_id, tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.user_id
    )
    db.add(room)
    await db.flush()
    await reconcile_room_members(db, room, authz=authz)
    change = await on_resource_created(db, room, mode=authz.mode)
    await record_room_event(db, room, context.user_id, audit_actions.ROOM_CREATE)
    receipt = _creation_receipt(room, context)
    await db.commit()
    await apply_lifecycle(change, authz)
    return await _creation_result(db, context, authz, receipt), True


async def _room_for_change(
    db: AsyncSession, context: OrgContext, authz: AuthzService, room_id: UUID, permission: str
) -> Room:
    # Membership changes and agent lifecycle writes acquire these parent locks first.
    await lock_execution_prefix(db, ExecutionLockCursor(), context)
    return await authorize_room(db, context, room_id, permission, for_update=True, authz=authz)


async def update(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    mode: RoomResponseMode,
) -> RoomDetail:
    room = await _room_for_change(db, context, authz, room_id, "can_edit_room")
    require_writable(room)
    if room.response_mode != mode:
        room.response_mode = mode
        room.updated_at = room.last_activity_at = datetime.now(UTC)
        await record_room_event(
            db, room, context.user_id, audit_actions.ROOM_UPDATE, {"response_mode": mode}
        )
    await db.commit()
    room = await authorize_room(db, context, room_id, authz=authz)
    return await detail(db, context, room, authz)


async def governance(
    db: AsyncSession, context: OrgContext, authz: AuthzService, room_id: UUID
) -> RoomGovernance:
    room = await authorize_room(db, context, room_id, "can_govern", access="read", authz=authz)
    held = await room_permissions(db, context, room, authz=authz)
    if "can_govern" not in held and "can_revoke" not in held:
        raise room_not_found()
    return RoomGovernance(
        id=room.id,
        archived_at=room.archived_at,
        permissions=[
            p for p in held if p in ("can_govern", "can_delete", "can_archive", "can_revoke")
        ],
    )


async def set_archived(
    db: AsyncSession, context: OrgContext, authz: AuthzService, room_id: UUID, *, archive: bool
) -> RoomLifecycle:
    room = await _room_for_change(db, context, authz, room_id, "can_archive")
    if archive != (room.archived_at is not None):
        now = datetime.now(UTC)
        if archive:
            room.work_generation += 1
        room.archived_at = now if archive else None
        room.updated_at = room.last_activity_at = now
        await record_room_event(
            db,
            room,
            context.user_id,
            audit_actions.ROOM_ARCHIVE if archive else audit_actions.ROOM_RESTORE,
        )
    result = RoomLifecycle.model_validate(room)
    await db.commit()
    return result


async def delete(db: AsyncSession, context: OrgContext, authz: AuthzService, room_id: UUID) -> None:
    mark_org_writer(db)
    room = await _room_for_change(db, context, authz, room_id, "can_delete")
    room.deleted_at = room.updated_at = datetime.now(UTC)
    change = await on_resource_deleted(db, room, mode=authz.mode)
    await db.flush()
    await reconcile_room_members(db, room, authz=authz)
    await record_room_event(db, room, context.user_id, audit_actions.ROOM_DELETE)
    await db.commit()
    await apply_lifecycle(change, authz)


async def change_agent(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    agent_id: UUID,
    role: RoomAgentRole,
    *,
    invite: bool,
    is_team_lead: bool | None = None,
) -> tuple[RoomAgentOut, bool]:
    room = await authorize_room(db, context, room_id, "can_manage_agents", authz=authz)
    require_writable(room)
    label = await rooms_participants.prepare_agent_label(
        db, context, room, authz, agent_id=agent_id, invite=invite
    )
    room = await _room_for_change(db, context, authz, room_id, "can_manage_agents")
    require_writable(room)
    if invite:
        member, changed = await rooms_participants.invite_agent(
            db, context, room, authz, agent_id=agent_id, role=role, label=label
        )
    else:
        member, changed = await rooms_participants.update_agent_role(
            db,
            context,
            room,
            authz,
            agent_id=agent_id,
            role=role,
            label=label,
            is_team_lead=is_team_lead,
        )
    if changed:
        room.updated_at = room.last_activity_at = datetime.now(UTC)
        action = audit_actions.ROOM_AGENT_INVITE if invite else audit_actions.ROOM_AGENT_ROLE_CHANGE
        await record_room_event(
            db,
            room,
            context.user_id,
            action,
            {
                "agent_id": str(agent_id),
                "role": role,
                **({"is_team_lead": is_team_lead} if is_team_lead is not None else {}),
            },
        )
    await db.commit()
    return member, changed


async def remove_agent(
    db: AsyncSession, context: OrgContext, authz: AuthzService, room_id: UUID, agent_id: UUID
) -> None:
    room = await _room_for_change(db, context, authz, room_id, "can_manage_agents")
    require_writable(room)
    await rooms_participants.remove_agent(db, context, room, authz, agent_id=agent_id)
    room.updated_at = room.last_activity_at = datetime.now(UTC)
    await record_room_event(
        db, room, context.user_id, audit_actions.ROOM_AGENT_REMOVE, {"agent_id": str(agent_id)}
    )
    await db.commit()
