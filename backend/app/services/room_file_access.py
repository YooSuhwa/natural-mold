"""Point-in-time audience and content checks shared by rooms' file readers and writers."""

from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_files import (
    FileOperation,
    InspectedRoomFile,
    RoomFileScope,
    inspect_room_file,
)
from app.exceptions import AppError
from app.models.room import Room, RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFileObject, RoomFilePublication
from app.schemas.room_files import RoomFileView
from app.services.room_file_objects import checked_object_bytes


async def access_file_room(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    permission: str,
    *,
    authz: AuthzService | None = None,
) -> tuple[Room, UUID]:
    service = authz or current_authz()
    room = await authorize_room(
        db,
        actor,
        room_id,
        permission,
        authz=service,
        access="revoke" if permission == "can_revoke" else None,
    )
    if room.archived_at and permission not in ("can_view", "can_revoke"):
        raise room_not_found()
    period = await db.scalar(
        room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(service))
    )
    if period is None:
        raise room_not_found()
    if rooms_multiplayer(service):
        await require_room_revocations_clear(db, actor, (f"room:{room_id}",))
    return room, period


@dataclass(frozen=True, slots=True)
class RoomFileRevokeCapability:
    all_versions: bool = False
    own_user_id: UUID | None = None

    def allows(self, approved_by: UUID) -> bool:
        return self.all_versions or self.own_user_id == approved_by


async def file_revoke_scope(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> tuple[RoomFileRevokeCapability, UUID]:
    service = authz or current_authz()
    if rooms_multiplayer(service):
        _, period = await access_file_room(db, actor, room_id, "can_revoke", authz=service)
        return RoomFileRevokeCapability(all_versions=True), period
    room, period = await access_file_room(db, actor, room_id, "can_view", authz=service)
    if room.user_id != actor.user_id:
        raise room_not_found()
    return RoomFileRevokeCapability(own_user_id=actor.user_id), period


async def file_revoke_capability(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    *,
    authz: AuthzService | None = None,
) -> RoomFileRevokeCapability:
    try:
        capability, _ = await file_revoke_scope(db, actor, room_id, authz=authz)
        return capability
    except AppError as error:
        if error.status in (403, 404):
            return RoomFileRevokeCapability()
        raise


def file_scope(
    actor: OrgContext, room_id: UUID, operation: FileOperation, subject: UUID
) -> RoomFileScope:
    return RoomFileScope(actor.tenant_id, room_id, actor.user_id, operation, subject)


def file_view(row: RoomFileCandidate | RoomFileVersion, digest: str) -> RoomFileView:
    return RoomFileView(
        id=row.id,
        file_id=row.file_id,
        version=row.version,
        name=row.name,
        media_type=cast("Literal['text/plain','text/markdown']", row.media_type),
        byte_size=row.byte_size,
        sha256=digest,
        created_at=row.created_at,
    )


async def retained_file_policy(
    db: AsyncSession, tenant_id: UUID, record: RoomFilePublication | RoomFileCandidate
) -> GatePolicy:
    policy = await read_room_publication_policy(db, tenant_id)
    if (record.policy_semantics, record.detector_version) != (
        room_policy_semantic_digest(policy),
        policy.detector_version,
    ):
        raise room_not_found()
    return policy


async def inspect_stored_file(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    scope: RoomFileScope,
    row: RoomFileCandidate | RoomFileVersion,
    record: RoomFileCandidate | RoomFilePublication,
) -> InspectedRoomFile:
    policy = await retained_file_policy(db, actor.tenant_id, record)
    obj = await db.get(RoomFileObject, record.object_id)
    if obj is None or (obj.tenant_id, obj.org_id, obj.room_id) != (
        actor.tenant_id,
        actor.org_id,
        room_id,
    ):
        raise room_not_found()
    content = await checked_object_bytes(
        obj, expected_size=row.byte_size, expected_sha256=record.sha256
    )
    try:
        checked = await inspect_room_file(
            policy,
            scope=scope,
            filename=row.name,
            media_type=row.media_type,
            content=content,
            direction="egress",
        )
    except GateRejected as error:
        if error.status == 422:
            raise room_not_found() from error
        raise
    if (checked.filename, checked.sha256) != (row.name, record.sha256):
        raise room_not_found()
    return checked
