"""Participant projections and room-local agent memberships for authorized rooms."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Row, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.agent_access import agent_object
from app.authz.candidates import candidate_predicate
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.room_access import room_not_found, rooms_multiplayer
from app.authz.room_agent_scope import live_room_agent_predicate, owned_room_agent_predicate
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.error_codes import agent_not_found
from app.exceptions import ConflictError, NotFoundError
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.room import Room, RoomAgent
from app.schemas.room import (
    RoomAgentCandidate,
    RoomAgentCandidates,
    RoomAgentOut,
    RoomAgentRole,
    RoomHumanOut,
    RoomParticipants,
)
from app.services.room_membership import room_people


def _member_scope(room: Room, context: OrgContext) -> ColumnElement[bool]:
    if (room.tenant_id, room.org_id) != (context.tenant_id, context.org_id):
        raise room_not_found()
    return and_(
        RoomAgent.room_id == room.id,
        RoomAgent.tenant_id == context.tenant_id,
        RoomAgent.org_id == context.org_id,
        RoomAgent.member_kind == "moldy_agent",
    )


def _members(
    room: Room, context: OrgContext, authz: AuthzService
) -> Select[tuple[RoomAgent, bool]]:
    query = (
        select(RoomAgent, Agent.id.is_not(None).label("available"))
        .outerjoin(Agent, live_room_agent_predicate())
        .where(_member_scope(room, context))
    )
    if not rooms_multiplayer(authz):
        query = query.where(owned_room_agent_predicate(context))
    return query


def _agent_out(member: RoomAgent, *, available: bool) -> RoomAgentOut:
    return RoomAgentOut.model_validate(
        {
            "agent_id": member.agent_id_snapshot,
            "display_name": member.agent_name_snapshot,
            "role": member.role,
            "availability": "available" if available else "unavailable",
        }
    )


async def participants(
    db: AsyncSession, context: OrgContext, room: Room, authz: AuthzService
) -> RoomParticipants:
    members = await db.execute(
        _members(room, context, authz).order_by(
            func.lower(RoomAgent.agent_name_snapshot), RoomAgent.agent_id_snapshot
        )
    )
    people = await room_people(db, room, include_shared=rooms_multiplayer(authz))
    return RoomParticipants(
        humans=[RoomHumanOut.model_validate(person, from_attributes=True) for person in people],
        agents=[_agent_out(member, available=available) for member, available in members],
    )


type _Invitee = tuple[UUID, str, UUID, bool]


def _invitees(context: OrgContext, authz: AuthzService) -> Select[_Invitee]:
    owned = private_scope_predicate(Agent, context)
    return select(Agent.id, Agent.name, Agent.user_id, owned.label("owned")).where(
        Agent.org_id == context.org_id,
        Agent.tenant_id == context.tenant_id,
        Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
        Agent.archived_at.is_(None),
        candidate_predicate(Agent, "agent", context) if rooms_multiplayer(authz) else owned,
    )


async def _runnable(
    rows: Sequence[Row[_Invitee]], context: OrgContext, authz: AuthzService
) -> list[Row[_Invitee]]:
    allowed = set(
        await authz.filter_visible(
            Principal.for_user(context),
            "can_run",
            [agent_object(agent_id) for agent_id, _, _, _ in rows],
            legacy=[agent_object(agent_id) for agent_id, _, _, owned in rows if owned],
            consistency="HIGHER_CONSISTENCY",
        )
    )
    return [row for row in rows if agent_object(row[0]) in allowed]


async def agent_candidates(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    search: str | None,
    limit: int,
) -> RoomAgentCandidates:
    existing = select(RoomAgent.agent_id_snapshot).where(_member_scope(room, context))
    query = _invitees(context, authz).where(Agent.id.not_in(existing))
    if search:
        term = search.strip().lower()
        query = query.where(
            or_(
                func.lower(Agent.name).contains(term, autoescape=True),
                func.lower(Agent.description).contains(term, autoescape=True),
            )
        )
    result = await db.stream(query.order_by(func.lower(Agent.name), Agent.id))
    items: list[RoomAgentCandidate] = []
    try:
        async for batch in result.partitions(50):
            items.extend(
                RoomAgentCandidate(agent_id=agent_id, display_name=name)
                for agent_id, name, _, _ in await _runnable(batch, context, authz)
            )
            if len(items) >= limit:
                break
    finally:
        await result.close()
    return RoomAgentCandidates(items=items[:limit])


async def invite_agent(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    agent_id: UUID,
    role: RoomAgentRole,
) -> tuple[RoomAgentOut, bool]:
    scope = _member_scope(room, context)
    rows = await db.execute(
        _invitees(context, authz).where(Agent.id == agent_id).with_for_update(read=True, of=Agent)
    )
    runnable = await _runnable(rows.all(), context, authz)
    if not runnable:
        raise agent_not_found()
    _, _, owner_id, _ = runnable[0]
    membership = await db.scalar(
        select(RoomAgent).where(scope, RoomAgent.agent_id_snapshot == agent_id)
    )
    if membership is not None:
        if membership.agent_id is None or membership.agent_owner_id_snapshot != owner_id:
            raise ConflictError("ROOM_AGENT_UNAVAILABLE", "Remove this membership before inviting")
        if membership.role != role:
            raise ConflictError("ROOM_AGENT_ALREADY_INVITED", "Agent already has a room role")
        return _agent_out(membership, available=True), False
    membership = RoomAgent(
        room_id=room.id,
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        agent_id=agent_id,
        agent_id_snapshot=agent_id,
        agent_owner_id_snapshot=owner_id,
        # Only policy-admitted names may be copied from the agent into the shared room.
        agent_name_snapshot=f"Agent {agent_id.hex[:8]}",
        role=role,
    )
    db.add(membership)
    await db.flush()
    return _agent_out(membership, available=True), True


async def _member(
    db: AsyncSession, context: OrgContext, room: Room, authz: AuthzService, agent_id: UUID
) -> tuple[RoomAgent, bool]:
    result = await db.execute(
        _members(room, context, authz)
        .where(RoomAgent.agent_id_snapshot == agent_id)
        .with_for_update(of=RoomAgent)
        .execution_options(populate_existing=True)
    )
    pair = result.tuples().one_or_none()
    if pair is None:
        raise NotFoundError("ROOM_AGENT_NOT_FOUND", "Room agent not found")
    return pair


async def update_agent_role(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    agent_id: UUID,
    role: RoomAgentRole,
) -> tuple[RoomAgentOut, bool]:
    membership, available = await _member(db, context, room, authz, agent_id)
    changed = membership.role != role
    if changed:
        if not available:
            raise ConflictError("ROOM_AGENT_UNAVAILABLE", "Room agent is unavailable")
        membership.role = role
        await db.flush()
    return _agent_out(membership, available=available), changed


async def remove_agent(
    db: AsyncSession, context: OrgContext, room: Room, authz: AuthzService, *, agent_id: UUID
) -> None:
    membership, _ = await _member(db, context, room, authz, agent_id)
    await db.delete(membership)
    await db.flush()
