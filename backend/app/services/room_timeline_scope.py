"""Current authority shared by an authenticated batch of Room projections."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import (
    authorize_room,
    room_not_found,
    room_permissions,
    rooms_multiplayer,
)
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_membership import RoomRole, effective_room_role
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_authors import RoomAuthorDirectory, load_room_authors


@dataclass(frozen=True, slots=True)
class RoomTimelineScope:
    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    room_id: UUID
    assignment_id: UUID | None
    period_id: UUID
    role: RoomRole
    writable: bool
    archived: bool
    permissions: frozenset[str]
    visibility_version: int
    visibility_digest: str
    policy: GatePolicy
    authz: AuthzService
    directory: RoomAuthorDirectory
    thread_id: UUID | None = None

    @property
    def policy_version(self) -> str:
        return self.policy.version

    def require_actor(self, actor: OrgContext) -> None:
        if (actor.tenant_id, actor.org_id, actor.user_id) != (
            self.tenant_id,
            self.org_id,
            self.user_id,
        ):
            raise room_not_found()


async def timeline_scope(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID | None = None,
    authz: AuthzService | None = None,
    thread_id: UUID | None = None,
) -> RoomTimelineScope:
    service = authz or current_authz()
    room = await authorize_room(db, actor, room_id, access="read", authz=service)
    shared = rooms_multiplayer(service)
    if shared:
        await require_room_revocations_clear(db, actor, (f"room:{room_id}",))
    period = await db.scalar(room_execution_period(actor, room_id, multiplayer=shared))
    role = await effective_room_role(db, actor, room_id, confirmed_only=shared)
    if period is None or role is None:
        raise room_not_found()
    permissions = frozenset(await room_permissions(db, actor, room, authz=service))
    policy = await read_room_publication_policy(db, actor.tenant_id)
    detail = None
    if assignment_id is not None:
        from app.services.room_timeline_assignments import authorize_assignment_detail

        detail = await authorize_assignment_detail(db, actor, room_id, assignment_id, service)
    directory = await load_room_authors(
        db, actor, room, service, policy=policy, permissions=permissions
    )
    writable = room.archived_at is None and "can_post" in permissions
    digest = ag_ui_request_digest(
        {
            "projection": 1,
            **({"thread": str(thread_id)} if thread_id is not None else {}),
            "scope": [
                str(actor.tenant_id),
                str(actor.org_id),
                str(actor.user_id),
                str(room.id),
                str(period),
            ],
            "role": role,
            "permissions": sorted(permissions),
            "writable": writable,
            "archived": room.archived_at is not None,
            "revision": room.journal_visibility_version,
            "policy": policy.version,
            "semantics": room_policy_semantic_digest(policy),
            "detail": detail,
            "assignment": str(assignment_id) if assignment_id else None,
            "participants": [
                entry.model_dump(mode="json", by_alias=True, exclude_none=True)
                for entry in sorted(directory.roster, key=lambda p: (p.kind, p.id))
            ],
            "authorPeriods": [
                [str(user_id), str(period_id)]
                for user_id, period_id in sorted(directory.member_periods.items())
                if directory.get("user", user_id) is not None
            ],
        }
    )
    return RoomTimelineScope(
        actor.tenant_id,
        actor.org_id,
        actor.user_id,
        room.id,
        assignment_id,
        period,
        role,
        writable,
        room.archived_at is not None,
        permissions,
        room.journal_visibility_version,
        digest,
        policy,
        service,
        directory,
        thread_id,
    )
