"""Resolve public references using the current room, actor and membership period."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_execution_actor import load_room_work_actor, require_room_revocations_clear
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.exceptions import AppError, ConflictError
from app.models.room import Room
from app.models.room_journal import RoomMessageVersion
from app.models.room_work import RoomMessage, RoomRequest
from app.schemas.room_message_commands import RoomEdit, RoomHide, RoomMessageCommand, RoomPost
from app.services.room_membership import room_people
from app.services.room_message_public_origin import has_public_message_origin
from app.services.room_reply_anchors import CheckedReply, recheck_reply_anchor


@dataclass(frozen=True, slots=True)
class MessageAccess:
    period_id: UUID
    room: Room
    message: RoomMessage | None = None
    version: RoomMessageVersion | None = None
    reply_thread_id: UUID | None = None
    reply_is_result: bool = False


def changed_message() -> ConflictError:
    return ConflictError("ROOM_MESSAGE_CHANGED", "메시지가 변경되었습니다. 다시 확인해 주세요.")


async def command_period(
    db: AsyncSession, actor: OrgContext, room_id: UUID, authz: AuthzService
) -> UUID:
    shared = rooms_multiplayer(authz)
    if shared:
        await require_room_revocations_clear(db, actor, (f"room:{room_id}",))
    period = await db.scalar(room_execution_period(actor, room_id, multiplayer=shared))
    if period is None:
        raise room_not_found()
    return period


async def _current_message(
    db: AsyncSession, actor: OrgContext, room_id: UUID, message_id: UUID
) -> tuple[RoomMessage, RoomMessageVersion] | None:
    return (
        (
            await db.execute(
                select(RoomMessage, RoomMessageVersion)
                .join(
                    RoomMessageVersion,
                    (RoomMessageVersion.message_id == RoomMessage.id)
                    & (RoomMessageVersion.version == RoomMessage.current_version)
                    & (RoomMessageVersion.room_id == RoomMessage.room_id),
                )
                .where(
                    RoomMessage.id == message_id,
                    RoomMessage.room_id == room_id,
                    RoomMessage.org_id == actor.org_id,
                    RoomMessage.tenant_id == actor.tenant_id,
                )
                .options(
                    defer(RoomMessage.body, raiseload=True),
                    defer(RoomMessageVersion.body, raiseload=True),
                )
                .execution_options(populate_existing=True)
            )
        )
        .tuples()
        .one_or_none()
    )


async def authorize_message_command(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomMessageCommand,
    *,
    reply_anchor: CheckedReply | None = None,
) -> MessageAccess:
    room = await authorize_room(
        db,
        actor,
        room_id,
        "can_moderate" if isinstance(command, RoomHide) else "can_post",
        authz=authz,
    )
    period = await command_period(db, actor, room_id, authz)
    if isinstance(command, RoomPost):
        if command.builder_return_session_id is not None:
            from app.services.room_builder_return import check_new_work_source

            await check_new_work_source(db, actor, authz, room_id, command)
        if command.request_agent:
            await authorize_room(db, actor, room_id, "can_request", authz=authz)
        if user_ids := command.ids("user"):
            actors = await room_people(db, room, include_shared=rooms_multiplayer(authz))
            if not set(user_ids).issubset(member.user_id for member in actors):
                raise room_not_found()
        for agent_id in command.ids("agent"):
            await load_room_work_actor(db, actor, room_id, agent_id, authz, include_policy=False)
        if command.file_version_ids:
            from app.services.room_file_materials import authorize_message_files

            await authorize_message_files(
                db,
                actor,
                room_id=room_id,
                file_version_ids=command.file_version_ids,
                authz=authz,
            )
        if not command.reply_to_message_id:
            return MessageAccess(period, room)
        checked = await recheck_reply_anchor(
            db, actor, authz, room_id, command, period, reply_anchor
        )
        return MessageAccess(
            period, room, reply_thread_id=checked.thread_id, reply_is_result=checked.is_result
        )
    current = await _current_message(db, actor, room_id, command.message_id)
    if current is None:
        raise room_not_found()
    message, version = current
    await authorize_room(db, actor, room_id, access="read", authz=authz)
    if not await has_public_message_origin(db, message):
        raise room_not_found()
    if isinstance(command, RoomEdit) and await db.scalar(
        select(RoomRequest.id).where(
            RoomRequest.room_id == room_id,
            RoomRequest.message_id == message.id,
            RoomRequest.automation_event_id.is_not(None),
        )
    ):
        raise room_not_found()
    own = message.authored_in_period(actor.user_id, period)
    if (isinstance(command, RoomHide) and own) or (not isinstance(command, RoomHide) and not own):
        raise room_not_found()
    return MessageAccess(period, room, message, version)


def require_message_writable(access: MessageAccess, command: RoomMessageCommand) -> None:
    if access.room.archived_at is not None:
        raise AppError("ROOM_READ_ONLY", "보관된 룸은 변경할 수 없습니다.", 403)
    if access.version is not None and access.version.state not in ("posted", "edited"):
        raise changed_message()
    if not isinstance(command, RoomPost) and (
        access.version is None or command.expected_version != access.version.version
    ):
        raise changed_message()
