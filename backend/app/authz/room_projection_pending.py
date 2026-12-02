"""Projection barriers for the platform worker confirming effective Room membership."""

from datetime import UTC, datetime

from sqlalchemy import String, and_, cast, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.revocations import ORG_WIDE_SCOPES
from app.authz.room_membership import room_member_paths
from app.models.authz import AuthzOutbox, AuthzRevocation
from app.models.organization_group import Group
from app.models.room import Room


async def room_projection_pending(
    db: AsyncSession, room: Room, *, now: datetime | None = None
) -> bool:
    """Check pending tuples and deny markers before accepting a fresh can_view answer."""
    room_ref = f"room:{room.id}"
    org_ref = f"organization:{room.org_id}"
    tenant_ref = f"tenant:{room.tenant_id}"
    paths = room_member_paths(
        room.tenant_id, room.org_id, now or datetime.now(UTC), room_id=room.id
    ).subquery()
    # FGA uses hyphenated UUIDs. SQLite stores UUIDs as hex and PostgreSQL uses native UUID.
    people = select(literal("user:") + func.replace(cast(paths.c.user_id, String), "-", "")).cte()
    people_refs = select(people)
    group_refs = select(literal("group:") + func.replace(cast(Group.id, String), "-", "")).where(
        Group.tenant_id == room.tenant_id, Group.org_id == room.org_id
    )

    target = AuthzOutbox.tuple["object"].as_string()
    relation = AuthzOutbox.tuple["relation"].as_string()
    subject = AuthzOutbox.tuple["user"].as_string()
    candidate = func.replace(subject, "-", "").in_(people_refs)
    queued = (
        select(AuthzOutbox.id)
        .where(
            AuthzOutbox.processed_at.is_(None),
            or_(
                # A removed owner or grant may no longer occur in the source query.
                target == room_ref,
                and_(
                    target == org_ref,
                    or_(
                        relation == "tenant",
                        and_(
                            relation.in_(("member", "admin", "builder")),
                            or_(candidate, subject.startswith("group:")),
                        ),
                    ),
                ),
                and_(target == tenant_ref, relation.in_(("member", "admin")), candidate),
                and_(
                    relation == "member",
                    candidate,
                    func.replace(target, "-", "").in_(group_refs),
                ),
            ),
        )
        .exists()
    )
    blocking_marker = (
        select(AuthzRevocation.id)
        .where(
            AuthzRevocation.finalized_at.is_(None),
            AuthzRevocation.tenant_id == room.tenant_id,
            AuthzRevocation.org_id == room.org_id,
            or_(
                AuthzRevocation.object == room_ref,
                and_(
                    AuthzRevocation.scope.in_(ORG_WIDE_SCOPES),
                    func.replace(AuthzRevocation.subject, "-", "").in_(people_refs),
                ),
            ),
        )
        .exists()
    )
    return bool(await db.scalar(select(or_(queued, blocking_marker))))
