"""GrantService: share and delegation writes on ``resource_grants`` (plan 8.2, 8.6, 7.2.1).

Every change runs in the caller's transaction: the grant row and its outbox rows are
written together, so a rollback leaves neither. After the caller commits, ``apply``
pushes the rows to OpenFGA at once (best effort); failures stay queued for the C-05
worker. Lock order: the organization row (``record_revocation`` epoch bump, only when
access can shrink), then the object (``lock_object``), then the queue rows.

* Revocation (8.6): marker, ``revoking`` and the per-key deletes commit together; the grant
  becomes ``revoked`` and the marker is finalized once OpenFGA confirmed the deletes.
* An in-place change of an active grant (expiry, run sources, any condition) may narrow
  access, so it records a ``scope=grant`` marker that finalizes when the rewrite lands.
* Expiry (8.6 item 7, C-05 job): ``expire`` closes a grant past ``expires_at`` through the
  same revocation path with a system actor (audit ``grant.expire``).

Policy (who may share what, stage caps, owner self-revocation) is the caller's (E-01).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.error_codes import authorization_error
from app.authz.grant_audit import AuditExtra, audit_grant
from app.authz.grant_completion import (
    GRANTS_TABLE,
    MARKERS_TABLE,
    complete_revocations,
    marker_refs,
)
from app.authz.grant_projection import change_ops, lock_object, lock_org_row, org_scope
from app.authz.grant_validation import (
    GrantRequest,
    GrantTarget,
    check_principal,
    check_request,
    check_target,
    desired_row,
    invalid,
)
from app.authz.org_context import OrgContext
from app.authz.outbox import OutboxRun, Sessions, TupleWriter, apply_now, enqueue
from app.authz.revocations import finalize_revocations, record_revocation
from app.authz.room_member_audit import room_member_granted, room_member_revoked
from app.authz.service_core import AuthzDecisions
from app.authz.tuple_loaders import grant_row
from app.authz.tuple_rows import GrantRow
from app.models.authz import AuthzRevocation, ResourceGrant
from app.models.organization import Tenant
from app.models.room import Room
from app.schemas.room import RoomMemberRole
from app.services.room_membership import reconcile_room_members

__all__ = ["GrantChange", "GrantRequest", "GrantService", "GrantTarget"]


@dataclass(frozen=True, slots=True)
class GrantChange:
    grant: ResourceGrant
    outbox_ids: tuple[UUID, ...]


async def _lock_room(db: AsyncSession, room_id: UUID, org_id: UUID, tenant_id: UUID) -> Room | None:
    # Workers have no actor execution prefix. Match the tenant -> organization order
    # of member removal even when all this worker does is expire a grant.
    await db.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update(read=True))
    await lock_org_row(db, org_id)
    return await db.scalar(
        select(Room)
        .where(Room.id == room_id, Room.org_id == org_id, Room.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


class GrantService:
    def __init__(
        self,
        writer: TupleWriter | None = None,
        sessions: Sessions | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        authz: AuthzDecisions | None = None,
    ) -> None:
        self._writer = writer
        self._sessions = sessions
        self._clock = clock
        self._authz = authz

    def _now(self) -> datetime:
        return self._clock() if self._clock is not None else datetime.now(UTC)

    async def grant(
        self,
        db: AsyncSession,
        ctx: OrgContext,
        target: GrantTarget,
        request: GrantRequest,
        *,
        reconcile_members: bool = True,
        previous_room_role: RoomMemberRole | None = None,
    ) -> GrantChange:
        """Insert the grant or change the active row of the same key in place.

        Compound room operations reconcile and audit the membership once, after all
        component grants have changed. Each component keeps its generic grant audit.
        """
        check_request(target, request)
        room = None
        if target.resource_type == "room":
            room = await _lock_room(db, target.resource_id, ctx.org_id, ctx.tenant_id)
            if room is None or room.deleted_at is not None:
                raise authorization_error("not_found")
            if room.archived_at is not None:
                raise invalid("archived")
            if request.principal_type == "user" and room.user_id == request.principal_id:
                raise invalid("owner")
        else:
            await check_target(db, ctx, target)
        now = self._now()
        await check_principal(db, ctx, request, resource_type=target.resource_type)
        existing = await _active(db, target, request)
        if existing is not None and existing.org_id != ctx.org_id:
            raise authorization_error("conflict")  # another organization's grant: never touched
        before = grant_row(existing) if existing is not None else None
        after = desired_row(ctx, target, request, before, now)
        marker = None
        if existing is not None and after is not before:
            marker = await _record(db, existing)
        scope = org_scope(
            target.resource_type, request.grant_kind, request.principal_type, ctx.org_id
        )
        await lock_object(db, target.resource_type, target.resource_id, org_id=scope)
        current = await _active(db, target, request)
        if _identity(current) != _identity(existing) or (
            current is not None and grant_row(current) != before
        ):
            raise authorization_error("conflict")  # changed while we waited for the lock
        grant = current or ResourceGrant(id=after.id, org_id=ctx.org_id, tenant_id=ctx.tenant_id)
        _assign(grant, after, request, ctx.user_id)
        db.add(grant)
        try:
            await db.flush()
        except IntegrityError as error:  # a concurrent first share; the caller rolls back
            raise authorization_error("conflict") from error
        ops = await change_ops(db, before=before, after=after, now=now)
        source = (MARKERS_TABLE, marker.id) if marker else (GRANTS_TABLE, grant.id)
        ids = await enqueue(db, ops, source_table=source[0], source_id=source[1], now=now)
        if marker is not None and not ids:
            await finalize_revocations(db, [marker.id], now=now)
        await audit_grant(db, ctx.user_id, _grant_action(request, before), grant, before)
        if room is not None and reconcile_members:
            await reconcile_room_members(db, room, now=now, authz=self._authz)
            await room_member_granted(
                db, room, ctx.user_id, grant, before=before, previous_role=previous_room_role
            )
        return GrantChange(grant, tuple(ids))

    async def revoke(
        self,
        db: AsyncSession,
        ctx: OrgContext,
        grant_id: UUID,
        *,
        audit: AuditExtra = None,
        reconcile_members: bool = True,
    ) -> GrantChange:
        """8.6 steps 1-2 in the caller's transaction; step 3 runs when the deletes land."""
        found = await db.get(ResourceGrant, grant_id, populate_existing=True)
        if found is None or found.org_id != ctx.org_id or found.state != "active":
            raise authorization_error("not_found")
        change = await self._close(
            db, found, ctx.user_id, audit, reconcile_members=reconcile_members
        )
        if change is None:
            raise authorization_error("conflict")
        return change

    async def revoke_as_system(
        self, db: AsyncSession, grant_id: UUID, *, audit: AuditExtra = None
    ) -> GrantChange | None:
        """Close an active grant for the platform (no user actor; F-03 delegation
        validator). ``None`` when it is no longer active (closed meanwhile)."""
        found = await db.get(ResourceGrant, grant_id, populate_existing=True)
        if found is None or found.state != "active":
            return None
        return await self._close(db, found, None, audit, system=True)

    async def expire(self, db: AsyncSession, grant_id: UUID) -> GrantChange | None:
        """8.6 item 7: close an active grant past ``expires_at`` like a revocation.

        Idempotent across workers: a grant another worker already closed (or that is no
        longer expired) returns ``None`` and the caller rolls back.
        """
        found = await db.get(ResourceGrant, grant_id, populate_existing=True)
        if found is None or not _expired(found, self._now()):
            return None
        return await self._close(db, found, None)

    async def _close(
        self,
        db: AsyncSession,
        found: ResourceGrant,
        actor: UUID | None,
        extra: AuditExtra = None,
        *,
        system: bool = False,
        reconcile_members: bool = True,
    ) -> GrantChange | None:
        """Marker, ``revoking`` and per-key deletes; ``None`` = closed meanwhile (roll back)."""
        room = None
        if found.resource_type == "room":
            room = await _lock_room(db, found.resource_id, found.org_id, found.tenant_id)
        now = self._now()
        if found.resource_type == "room":
            # A renewal or revoke may have committed while this caller waited for the room.
            # A superseded expiry must leave neither a marker nor a closed period.
            current = await db.get(ResourceGrant, found.id, populate_existing=True)
            if current is None or current.state != "active":
                return None
            if actor is None and not system and not _expired(current, now):
                return None
            found = current
        await _record(db, found)
        scope = org_scope(found.resource_type, found.grant_kind, found.principal_type, found.org_id)
        await lock_object(db, found.resource_type, found.resource_id, org_id=scope)
        grant = await db.scalar(
            select(ResourceGrant).where(
                ResourceGrant.id == found.id, ResourceGrant.state == "active"
            )
        )
        if grant is None or (actor is None and not system and not _expired(grant, now)):
            return None
        before = grant_row(grant)
        grant.state = "revoking"
        grant.revoked_by = actor
        await db.flush()
        ops = await change_ops(db, before=before, after=None, now=now)
        ids = await enqueue(db, ops, source_table=GRANTS_TABLE, source_id=grant.id, now=now)
        if not ids:  # another row still projects every key: nothing to wait for
            await complete_revocations(db, [grant.id], now=now)
        delegation = grant.grant_kind == "delegation"
        action = audit_actions.DELEGATION_REVOKE if delegation else audit_actions.GRANT_REVOKE
        action = audit_actions.GRANT_EXPIRE if actor is None and not system else action
        await audit_grant(db, actor, action, grant, extra=extra)
        if room is not None and reconcile_members:
            await reconcile_room_members(db, room, now=now, authz=self._authz)
            await room_member_revoked(
                db, room, actor, grant, expired=action == audit_actions.GRANT_EXPIRE, extra=extra
            )
        return GrantChange(grant, tuple(ids))

    async def list_grants(
        self, db: AsyncSession, ctx: OrgContext, resource_type: str, resource_id: UUID
    ) -> list[ResourceGrant]:
        """Active and revoking grants of the current organization on one object."""
        found = await db.scalars(
            select(ResourceGrant)
            .where(
                ResourceGrant.org_id == ctx.org_id,
                ResourceGrant.resource_type == resource_type,
                ResourceGrant.resource_id == resource_id,
                ResourceGrant.state.in_(("active", "revoking")),
            )
            .order_by(ResourceGrant.granted_at, ResourceGrant.id)
        )
        return list(found)

    async def apply(self, change: GrantChange) -> OutboxRun:
        """Call after commit (8.6 item 2); never raises, failures stay for the worker."""
        if self._writer is None or self._sessions is None:
            return OutboxRun()
        return await apply_now(
            self._sessions,
            self._writer,
            change.outbox_ids,
            now=self._clock() if self._clock is not None else None,
            authz=self._authz,
        )


async def _active(
    db: AsyncSession, target: GrantTarget, request: GrantRequest
) -> ResourceGrant | None:
    return await db.scalar(
        select(ResourceGrant)
        .where(
            ResourceGrant.resource_type == target.resource_type,
            ResourceGrant.resource_id == target.resource_id,
            ResourceGrant.relation == request.relation,
            ResourceGrant.principal_type == request.principal_type,
            ResourceGrant.principal_id == request.principal_id,
            ResourceGrant.state == "active",
        )
        .execution_options(populate_existing=True)
    )


def _identity(grant: ResourceGrant | None) -> UUID | None:
    return None if grant is None else grant.id


async def _record(db: AsyncSession, grant: ResourceGrant) -> AuthzRevocation:
    subject, obj = marker_refs(grant)
    return await record_revocation(
        db,
        org_id=grant.org_id,
        tenant_id=grant.tenant_id,
        scope="grant",
        subject=subject,
        object=obj,
    )


def _grant_action(request: GrantRequest, before: GrantRow | None) -> str:
    if request.grant_kind == "delegation":
        return audit_actions.DELEGATION_CREATE
    return audit_actions.GRANT_UPDATE if before is not None else audit_actions.GRANT_CREATE


def _assign(grant: ResourceGrant, row: GrantRow, request: GrantRequest, actor: UUID) -> None:
    grant.state = "active"
    grant.resource_type, grant.resource_id = row.resource_type, row.resource_id
    grant.relation = row.relation
    grant.principal_type, grant.principal_id = row.principal_type, row.principal_id
    grant.grant_kind = row.grant_kind
    grant.condition_name, grant.condition_context = row.condition_name, row.condition_context
    grant.expires_at = row.expires_at
    grant.source_link = request.source_link
    if grant.granted_at != row.granted_at:
        grant.granted_at, grant.granted_by = row.granted_at, actor


def _expired(grant: ResourceGrant, now: datetime) -> bool:
    expires = grant.expires_at
    if grant.state != "active" or expires is None:
        return False
    return (expires if expires.tzinfo else expires.replace(tzinfo=UTC)) <= now
