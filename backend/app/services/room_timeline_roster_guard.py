"""Room-scoped change detection for the viewer's projected author directory."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from functools import lru_cache
from uuid import UUID

from sqlalchemy import (
    DateTime,
    String,
    Uuid,
    and_,
    bindparam,
    cast,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import CompoundSelect

from app.authz.revocations import ORG_WIDE_SCOPES
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.room_membership import (
    ROOM_ROLE_ORDER,
    active_room_periods,
    room_member_paths,
    source_confirmed,
)
from app.conversation_gate.room_text import room_text_commands_available
from app.feature_settings import FEATURES_KEY, PROJECTS_ROOMS, ROOM_PROFILE_PHOTOS
from app.models.agent import Agent
from app.models.authz import AuthzOutbox, AuthzRevocation, ResourceGrant
from app.models.organization import Organization, Tenant
from app.models.organization_group import GroupMember
from app.models.room import RoomAgent
from app.models.user import User
from app.services.room_timeline_stream import RoomStreamKey

# Oversized or time-conditional inputs require a fresh exact decision.
_MAX_INPUTS = 2048


async def roster_guard_snapshot(db: AsyncSession) -> None:
    """Call before this session's first query to pin the directory and its change hint."""
    if db.get_bind().dialect.name == "postgresql":
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})


async def room_roster_hint(
    db: AsyncSession, key: RoomStreamKey, *, multiplayer: bool, now: datetime | None = None
) -> str | None:
    hint, _ = await read_room_roster_guard(db, key, multiplayer=multiplayer, now=now)
    return hint


@lru_cache(maxsize=4)
def _roster_query(postgres: bool, multiplayer: bool) -> CompoundSelect[tuple[str]]:
    """Reuse the SQL expression tree. Every execution binds its own scope and current time."""
    tenant_id = bindparam("guard_tenant", type_=Uuid)
    org_id = bindparam("guard_org", type_=Uuid)
    room_id = bindparam("guard_room", type_=Uuid)
    stamp = bindparam("guard_at", type_=DateTime(timezone=True))
    row = func.json_build_array if postgres else func.json_array
    paths = room_member_paths(
        tenant_id, org_id, stamp, room_id=room_id, include_shared=multiplayer
    ).subquery()
    # Use native SQL types for filtering. Serialize only the narrow change inputs.
    periods = active_room_periods(tenant_id, org_id, room_id, stamp).subquery()
    people = (
        select(
            cast(
                row(
                    literal("person"),
                    paths.c.user_id,
                    periods.c.id,
                    paths.c.role,
                    User.is_super_user,
                    User.display_name,
                    User.name,
                    User.avatar_mode,
                    User.avatar_color,
                    User.avatar_initials,
                    User.avatar_updated_at,
                    User.avatar_image_path,
                    paths.c.source,
                    paths.c.source_id,
                    cast(periods.c.confirmed_sources, String) if multiplayer else literal("null"),
                ),
                String,
            )
        )
        .select_from(paths)
        .join(User, User.id == paths.c.user_id)
        .join(periods, periods.c.user_id == paths.c.user_id, isouter=not multiplayer)
    )
    if multiplayer:
        people = people.where(periods.c.confirmed_sources.is_not(None))
    room_agents = (
        select(
            RoomAgent.agent_id_snapshot.label("agent_id"),
            RoomAgent.agent_owner_id_snapshot,
            RoomAgent.role,
            Agent.name,
            Agent.image_path,
            Agent.updated_at,
        )
        .join(Agent, live_room_agent_predicate())
        .where(
            RoomAgent.tenant_id == tenant_id,
            RoomAgent.org_id == org_id,
            RoomAgent.room_id == room_id,
            RoomAgent.member_kind == "moldy_agent",
        )
        .cte()
    )
    agents = select(cast(row(literal("agent"), *room_agents.c), String))
    org = (
        select(
            cast(
                row(
                    literal("org"),
                    Organization.authz_epoch,
                    Tenant.settings["kind"].as_string(),
                    Tenant.settings[FEATURES_KEY][PROJECTS_ROOMS].as_string(),
                    Organization.settings[FEATURES_KEY][PROJECTS_ROOMS].as_string(),
                    Tenant.settings[FEATURES_KEY][ROOM_PROFILE_PHOTOS].as_string(),
                    Organization.settings[FEATURES_KEY][ROOM_PROFILE_PHOTOS].as_string(),
                ),
                String,
            )
        )
        .join_from(Organization, Tenant, Tenant.id == Organization.tenant_id)
        .where(Organization.id == org_id, Tenant.id == tenant_id)
    )
    queries = [people, agents, org]
    if multiplayer:
        g = ResourceGrant
        candidates = (
            select(
                g.id,
                g.resource_id,
                g.relation,
                g.principal_type,
                g.principal_id,
                g.condition_name,
                g.granted_at,
                g.expires_at,
            )
            .where(
                g.tenant_id == tenant_id,
                g.org_id == org_id,
                g.resource_type == "agent",
                g.resource_id.in_(select(room_agents.c.agent_id)),
                g.state == "active",
                or_(g.expires_at.is_(None), g.expires_at > stamp),
            )
            .cte()
        )
        grants = select(cast(row(literal("grant"), *candidates.c), String))
        groups = select(
            cast(
                row(
                    literal("group"),
                    GroupMember.group_id,
                    GroupMember.user_id,
                    GroupMember.added_at,
                ),
                String,
            )
        ).where(
            GroupMember.tenant_id == tenant_id,
            GroupMember.org_id == org_id,
            GroupMember.group_id.in_(
                select(candidates.c.principal_id).where(candidates.c.principal_type == "group")
            ),
        )
        agent_refs = select(
            literal("agent:") + func.replace(cast(room_agents.c.agent_id, String), "-", "")
        )
        people_refs = select(
            literal("user:") + func.replace(cast(paths.c.user_id, String), "-", "")
        )
        room_ref = bindparam("guard_room_ref", type_=String)
        markers = select(
            cast(
                row(
                    literal("revocation"),
                    AuthzRevocation.id,
                    AuthzRevocation.scope,
                    AuthzRevocation.subject,
                    AuthzRevocation.object,
                ),
                String,
            )
        ).where(
            AuthzRevocation.tenant_id == tenant_id,
            AuthzRevocation.org_id == org_id,
            AuthzRevocation.finalized_at.is_(None),
            or_(
                AuthzRevocation.object == room_ref,
                func.replace(AuthzRevocation.object, "-", "").in_(agent_refs),
                and_(
                    AuthzRevocation.scope.in_(ORG_WIDE_SCOPES),
                    func.replace(AuthzRevocation.subject, "-", "").in_(people_refs),
                ),
            ),
        )
        # Projection completion can change a BatchCheck before another source write.
        target = AuthzOutbox.tuple["object"].as_string()
        group_refs = select(
            literal("group:") + func.replace(cast(candidates.c.principal_id, String), "-", "")
        ).where(candidates.c.principal_type == "group")
        pending = select(cast(row(literal("pending"), AuthzOutbox.seq), String)).where(
            AuthzOutbox.processed_at.is_(None),
            or_(
                target.in_(
                    (
                        room_ref,
                        bindparam("guard_org_ref", type_=String),
                        bindparam("guard_tenant_ref", type_=String),
                    )
                ),
                func.replace(target, "-", "").in_(agent_refs),
                func.replace(target, "-", "").in_(group_refs),
            ),
        )
        queries.extend((grants, groups, markers, pending))
    return union_all(*queries).limit(_MAX_INPUTS + 1)


async def read_room_roster_guard(
    db: AsyncSession, key: RoomStreamKey, *, multiplayer: bool, now: datetime | None = None
) -> tuple[str | None, dict[UUID, tuple[UUID, str, bool]]]:
    """One bounded query per Room batch. A difference only requests exact re-projection."""
    stamp = now or datetime.now(UTC)
    params = {
        "guard_tenant": key.tenant_id,
        "guard_org": key.org_id,
        "guard_room": key.room_id,
        "guard_at": stamp,
        "guard_room_ref": f"room:{key.room_id}",
        "guard_org_ref": f"organization:{key.org_id}",
        "guard_tenant_ref": f"tenant:{key.tenant_id}",
    }
    statement = _roster_query(db.get_bind().dialect.name == "postgresql", multiplayer)
    rows = (await db.scalars(statement, params)).all()
    if len(rows) > _MAX_INPUTS:
        return None, {}
    roles: dict[UUID, tuple[UUID, str, bool]] = {}
    atoms: list[str] = []
    for encoded in rows:
        data = json.loads(encoded)
        if data[0] == "person":
            confirmed_sources = json.loads(data.pop())
            if multiplayer and not source_confirmed(
                confirmed_sources or {}, data[-2], UUID(data[-1]), stamp
            ):
                continue
            user, period, role, operator = data[1:5]
            if period:
                user_id = UUID(user)
                previous = roles.get(user_id)
                if previous is None or ROOM_ROLE_ORDER.index(role) < ROOM_ROLE_ORDER.index(
                    previous[1]
                ):
                    roles[user_id] = UUID(period), role, bool(operator)
        elif data[0] == "pending" or (data[0] == "grant" and data[6] is not None):
            # An arbitrary FGA condition may change as wall time advances.
            return None, {}
        atoms.append(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    atoms.sort()
    digest = hashlib.sha256()
    digest.update(bytes((multiplayer, room_text_commands_available())))
    for atom in atoms:
        digest.update(atom.encode())
        digest.update(b"\n")
    return digest.hexdigest(), roles
