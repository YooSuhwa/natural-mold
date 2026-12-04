"""Room membership audit events for durable sharing and ownership changes."""

from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.grant_audit import AuditExtra
from app.authz.share_rules import utc
from app.authz.tuple_rows import GrantRow
from app.models.authz import ResourceGrant
from app.models.room import Room
from app.schemas.room import RoomMemberRole
from app.services.room_audit import record_room_event

RoomTransferReason = Literal["member_exit", "owner_transfer", "governance_transfer"]


def _grant_metadata(grant: ResourceGrant, reason: str) -> dict[str, object]:
    return {
        "grant_id": str(grant.id),
        "principal_id": str(grant.principal_id),
        "source": "group" if grant.principal_type == "group" else "direct",
        "role": grant.relation,
        "reason": reason,
    }


async def room_member_granted(
    db: AsyncSession,
    room: Room,
    actor_id: UUID,
    grant: ResourceGrant,
    *,
    before: GrantRow | None,
    previous_role: RoomMemberRole | None,
) -> None:
    if previous_role is not None and previous_role != grant.relation:
        metadata = _grant_metadata(grant, "role_changed")
        metadata["previous_role"] = previous_role
        action = audit_actions.ROOM_MEMBER_ROLE_CHANGE
    elif before is None:
        metadata = _grant_metadata(grant, "shared")
        action = audit_actions.ROOM_MEMBER_ADD
    elif utc(before.expires_at) != utc(grant.expires_at):
        metadata = _grant_metadata(grant, "expiry_changed")
        action = audit_actions.ROOM_MEMBER_EXPIRY_CHANGE
    else:
        return
    await record_room_event(db, room, actor_id, action, metadata)


async def room_member_revoked(
    db: AsyncSession,
    room: Room,
    actor_id: UUID | None,
    grant: ResourceGrant,
    *,
    expired: bool,
    extra: AuditExtra,
) -> None:
    flags = extra or {}
    if expired:
        reason = "expired"
    elif flags.get("member_exit") is True:
        reason = "member_exit"
    elif flags.get("self_revoke") is True:
        reason = "self_revoke"
    elif flags.get("governance") is True:
        reason = "governance_revoke"
    else:
        reason = "system_revoke" if actor_id is None else "revoked"
    action = audit_actions.ROOM_MEMBER_EXPIRE if expired else audit_actions.ROOM_MEMBER_REMOVE
    await record_room_event(db, room, actor_id, action, _grant_metadata(grant, reason))


async def room_ownership_transferred(
    db: AsyncSession,
    room: Room,
    actor_id: UUID,
    *,
    previous_owner: UUID | None,
    new_owner: UUID,
    keep_manager: bool,
    reason: RoomTransferReason,
) -> None:
    await record_room_event(
        db,
        room,
        actor_id,
        audit_actions.ROOM_OWNERSHIP_TRANSFER,
        {
            "previous_owner_id": str(previous_owner) if previous_owner else None,
            "new_owner_id": str(new_owner),
            "keep_manager": keep_manager,
            "reason": reason,
        },
    )
