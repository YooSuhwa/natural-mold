"""Room visibility, governance and the owner-only rollout boundary (R6, R8, R23)."""

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import denials
from app.authz.client import AuthzUnavailable
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.org_permissions import organization_permissions
from app.authz.principal import Principal
from app.authz.private_actor import require_private_actor
from app.authz.room_membership import (
    RoomRole,
    confirmed_room_member_predicate,
    effective_room_role,
    room_member_predicate,
)
from app.authz.scoping import org_scoped
from app.authz.service import AuthzService
from app.exceptions import AppError, NotFoundError
from app.feature_settings import PROJECTS_ROOMS, Effective, effective_setting
from app.models.organization import TenantRoleGrant
from app.models.room import Room

RoomAccess = Literal["read", "write", "revoke"]
_READ_PERMISSIONS: Final = frozenset({"can_view", "can_govern", "can_revoke"})
_REVOKE_PERMISSIONS: Final = frozenset({"can_view", "can_revoke"})
_READ_ONLY_ACTIONS: Final = frozenset({"can_view", "can_revoke"})

_MEMBER: Final = ("can_view", "can_post", "can_request")
_EDITOR: Final = (*_MEMBER, "can_edit_room")
_MANAGER: Final = (
    *_EDITOR,
    "can_manage_members",
    "can_share",
    "can_manage_agents",
    "can_manage_work",
    "can_moderate",
    "can_revoke",
    "can_archive",
    "can_delete",
)
_OWNER: Final = (*_MANAGER, "can_govern")
_ROLE_PERMISSIONS: Final[dict[RoomRole, tuple[str, ...]]] = {
    "member": _MEMBER,
    "editor": _EDITOR,
    "manager": _MANAGER,
    "owner": _OWNER,
}
_GOVERNANCE: Final = frozenset(("can_revoke", "can_archive", "can_delete", "can_govern"))
_SINGLE_OWNER: Final = frozenset[str](_OWNER).difference(
    {
        "can_share",
        "can_revoke",
        "can_manage_members",
        "can_govern",
    }
)


def room_not_found() -> NotFoundError:
    return NotFoundError("ROOM_NOT_FOUND", "룸을 찾을 수 없습니다")


def rooms_multiplayer(authz: AuthzService) -> bool:
    return authz.enforces("room") and authz.enforces("agent")


def _read_only() -> AppError:
    return AppError("ROOM_READ_ONLY", "룸 기록은 읽을 수 있지만 현재 변경할 수 없습니다.", 403)


async def _room_setting(db: AsyncSession, context: OrgContext) -> Effective:
    """Routine rollback preserves reads. Incident stop and revoked actor scope do not."""
    await require_private_actor(db, context)
    setting = await effective_setting(db, PROJECTS_ROOMS, context)
    if setting.reason == "operator_stop":
        raise room_not_found()
    return setting


async def _require_room_admission(db: AsyncSession, context: OrgContext) -> None:
    if (await _room_setting(db, context)).value is not True:
        raise _read_only()


async def require_room_sharing(db: AsyncSession, context: OrgContext, authz: AuthzService) -> None:
    await _require_room_admission(db, context)
    if not rooms_multiplayer(authz):
        raise AppError("ROOM_SHARING_UNAVAILABLE", "현재 이 조직에서 룸을 공유할 수 없습니다", 403)


async def require_room_creation(
    db: AsyncSession, context: OrgContext, *, authz: AuthzService | None = None
) -> None:
    await _require_room_admission(db, context)
    service = authz or current_authz()
    if rooms_multiplayer(service):
        try:
            allowed = await service.check(
                Principal.for_user(context),
                "can_create_room",
                f"organization:{context.org_id}",
                consistency="HIGHER_CONSISTENCY",
            )
        except AuthzUnavailable as error:
            raise denials.authz_unavailable() from error
        if not allowed:
            raise denials.capability_required("can_create_room")


async def _current_governor(db: AsyncSession, context: OrgContext) -> bool:
    tenant_admin = await db.scalar(
        select(TenantRoleGrant.id).where(
            TenantRoleGrant.tenant_id == context.tenant_id,
            TenantRoleGrant.user_id == context.user_id,
            TenantRoleGrant.role == "admin",
        )
    )
    if tenant_admin is not None:
        return True
    roles, _ = await organization_permissions(db, context.org_id, context.user_id)
    return "admin" in roles


async def _held(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    requested: Collection[str],
    service: AuthzService,
) -> set[str]:
    if not rooms_multiplayer(service):
        return (
            set(requested).intersection(_SINGLE_OWNER) if room.user_id == context.user_id else set()
        )

    role = await effective_room_role(db, context, room.id, confirmed_only=True)
    member_rights = set(_ROLE_PERMISSIONS[role]).intersection(requested) if role else set()
    governance_rights = _GOVERNANCE.intersection(requested)
    if governance_rights and not await _current_governor(db, context):
        governance_rights = frozenset()
    candidates = member_rights | governance_rights
    if not candidates:
        return set()

    obj = f"room:{room.id}"
    try:
        answers = await service.batch_check(
            Principal.for_user(context),
            [(permission, obj) for permission in sorted(candidates)],
            consistency="HIGHER_CONSISTENCY",
        )
    except AuthzUnavailable as error:
        raise denials.authz_unavailable() from error
    # A governor may change lifecycle/ownership metadata without seeing room content.
    if not answers.get(("can_view", obj)):
        candidates = set(governance_rights)
    return {permission for permission in candidates if answers[(permission, obj)]}


async def room_manager_access(
    db: AsyncSession, context: OrgContext, room: Room, *, authz: AuthzService | None = None
) -> bool:
    """Distinguish a manager's grant revocation from an administrator's for the audit."""
    held = await _held(db, context, room, ("can_view", "can_share"), authz or current_authz())
    return "can_share" in held


async def authorize_room(
    db: AsyncSession,
    context: OrgContext,
    room_id: UUID,
    permission: str = "can_view",
    *,
    for_update: bool = False,
    access: RoomAccess | None = None,
    authz: AuthzService | None = None,
) -> Room:
    intent = access or ("read" if permission == "can_view" and not for_update else "write")
    if intent == "read" and permission not in _READ_PERMISSIONS:
        raise ValueError(f"{permission} does not authorize retained room reads")
    if intent == "revoke" and permission not in _REVOKE_PERMISSIONS:
        raise ValueError(f"{permission} does not authorize security revocation")
    writable = (await _room_setting(db, context)).value is True
    service = authz or current_authz()
    stmt = org_scoped(select(Room), Room, context).where(
        Room.id == room_id, Room.deleted_at.is_(None)
    )
    if not rooms_multiplayer(service):
        stmt = stmt.where(Room.user_id == context.user_id)
    if for_update:
        stmt = stmt.with_for_update()
    room = await db.scalar(stmt.execution_options(populate_existing=True))
    if room is None:
        raise room_not_found()
    held = await _held(db, context, room, ("can_view", permission), service)
    if permission in held:
        if not writable and intent not in ("read", "revoke"):
            raise _read_only()
        return room
    if "can_view" in held:
        raise denials.permission_required(permission, request_access=False)
    raise room_not_found()


async def room_permissions(
    db: AsyncSession, context: OrgContext, room: Room, *, authz: AuthzService | None = None
) -> list[str]:
    """Permissions for a room already resolved in the active actor and feature scope."""
    if room.org_id != context.org_id or room.tenant_id != context.tenant_id or room.deleted_at:
        return []
    writable = (await _room_setting(db, context)).value is True
    offered = _OWNER if writable else _READ_ONLY_ACTIONS
    held = await _held(db, context, room, offered, authz or current_authz())
    return [permission for permission in _OWNER if permission in held]


async def room_list_candidates(
    db: AsyncSession, context: OrgContext, service: AuthzService
) -> Select[tuple[Room]]:
    await _room_setting(db, context)
    stmt = org_scoped(select(Room), Room, context).where(Room.deleted_at.is_(None))
    if rooms_multiplayer(service):
        return stmt.where(room_member_predicate(context), confirmed_room_member_predicate(context))
    return stmt.where(Room.user_id == context.user_id)


async def visible_rooms(
    db: AsyncSession,
    context: OrgContext,
    *,
    archived: bool = False,
    include_archived: bool = False,
    offset: int = 0,
    limit: int = 50,
    ids: Collection[UUID] | None = None,
    after: tuple[datetime, UUID] | None = None,
    matches_display: Callable[[Room], bool] | None = None,
    authz: AuthzService | None = None,
) -> list[Room]:
    """Paginate confirmed visibility; a skipped OpenFGA candidate never takes a page slot."""
    service = authz or current_authz()
    stmt = await room_list_candidates(db, context, service)
    if matches_display:
        stmt = stmt.where(Room.name.is_not(None) | Room.purpose.is_not(None))
    if not include_archived:
        stmt = stmt.where(Room.archived_at.is_not(None) if archived else Room.archived_at.is_(None))
    if ids is not None:
        stmt = stmt.where(Room.id.in_(ids))
    if after is not None:
        stamp, room_id = after
        stmt = stmt.where(
            (Room.last_activity_at < stamp)
            | ((Room.last_activity_at == stamp) & (Room.id > room_id))
        )
    stmt = stmt.order_by(Room.last_activity_at.desc(), Room.id).execution_options(
        populate_existing=True
    )
    multiplayer = rooms_multiplayer(service)
    if not multiplayer and matches_display is None:
        return list(await db.scalars(stmt.offset(offset).limit(limit)))

    principal = Principal.for_user(context)
    remaining_skip = offset
    result: list[Room] = []
    candidates = await db.stream_scalars(stmt.execution_options(yield_per=50))
    try:
        async for rows in candidates.partitions(50):
            kept = [row for row in rows if matches_display(row)] if matches_display else rows
            if multiplayer and kept:
                visible = set(
                    await service.filter_visible(
                        principal,
                        "can_view",
                        [f"room:{row.id}" for row in kept],
                        legacy=[],
                        consistency="HIGHER_CONSISTENCY",
                    )
                )
                kept = [row for row in kept if f"room:{row.id}" in visible]
            result.extend(kept[remaining_skip : remaining_skip + limit - len(result)])
            remaining_skip = max(0, remaining_skip - len(kept))
            if len(result) >= limit:
                break
    finally:
        await candidates.close()
    return result
