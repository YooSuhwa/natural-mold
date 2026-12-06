"""Participant projections and room-local agent memberships for authorized rooms."""

import hmac
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from uuid import UUID

from sqlalchemy import Row, Select, and_, func, literal, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.agent_access import agent_object
from app.authz.candidates import candidate_predicate
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_agent_scope import live_room_agent_predicate, owned_room_agent_predicate
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import room_text_commands_available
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
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_authors import inspect_display_names, recheck_display_policy
from app.services.room_membership import RoomPerson, room_people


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


def _agent_out(member: RoomAgent, *, available: bool, name: str) -> RoomAgentOut:
    return RoomAgentOut.model_validate(
        {
            "agent_id": member.agent_id_snapshot,
            "display_name": name,
            "role": member.role,
            "is_team_lead": available and member.is_team_lead,
            "availability": "available" if available else "unavailable",
        }
    )


async def _period(
    db: AsyncSession, actor: OrgContext, room_id: UUID, authz: AuthzService
) -> UUID | None:
    return await db.scalar(
        room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
    )


async def _current_access(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    authz: AuthzService,
    period: UUID | None,
    *,
    manage: bool,
) -> Room:
    room = await authorize_room(
        db, actor, room_id, "can_manage_agents" if manage else "can_view", authz=authz
    )
    if rooms_multiplayer(authz):
        await require_room_revocations_clear(db, actor, (f"room:{room_id}",))
    if manage:
        from app.services.rooms import require_writable

        require_writable(room)
    if await _period(db, actor, room_id, authz) != period:
        raise room_not_found()
    return room


@dataclass(frozen=True, slots=True)
class _AgentSource:
    membership_id: UUID
    agent_id: UUID
    owner_id: UUID
    name: str
    role: str
    is_team_lead: bool
    available: bool


async def _roster(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
) -> tuple[list[RoomPerson], list[_AgentSource]]:
    members = (
        (
            await db.execute(
                _members(room, context, authz)
                .order_by(func.lower(RoomAgent.agent_name_snapshot), RoomAgent.agent_id_snapshot)
                .execution_options(populate_existing=True)
            )
        )
        .tuples()
        .all()
    )
    return await room_people(db, room, include_shared=rooms_multiplayer(authz)), [
        _AgentSource(
            member.id,
            member.agent_id_snapshot,
            member.agent_owner_id_snapshot,
            member.agent_name_snapshot,
            member.role,
            member.is_team_lead,
            available,
        )
        for member, available in members
    ]


async def participants(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    standalone: bool = False,
) -> RoomParticipants:
    room_id = room.id
    period = await _period(db, context, room_id, authz) if standalone else None
    people, agents = await _roster(db, context, room, authz)
    policy = await read_room_publication_policy(db, context.tenant_id)
    if standalone:
        await db.commit()
    names = await inspect_display_names(
        policy,
        [
            *(person.display_name for person in people),
            *(agent.name for agent in agents),
        ],
    )
    if standalone:
        current = await _current_access(db, context, room_id, authz, period, manage=False)
        if (people, agents) != await _roster(db, context, current, authz):
            raise GateRejected(GateReason.STALE_POLICY)
    await recheck_display_policy(db, policy)
    return RoomParticipants(
        humans=[
            RoomHumanOut(user_id=p.user_id, display_name=name, role=p.role, sources=list(p.sources))
            for p in people
            if (name := names[p.display_name])
        ],
        agents=[
            RoomAgentOut.model_validate(
                {
                    "agent_id": agent.agent_id,
                    "display_name": name,
                    "role": agent.role,
                    "is_team_lead": agent.available and agent.is_team_lead,
                    "availability": "available" if agent.available else "unavailable",
                }
            )
            for agent in agents
            if (name := names[agent.name])
        ],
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
    standalone: bool = False,
    candidate_id: UUID | None = None,
) -> RoomAgentCandidates:
    room_id = room.id
    period = await _period(db, context, room_id, authz) if standalone else None
    existing = select(RoomAgent.agent_id_snapshot).where(_member_scope(room, context))
    query = _invitees(context, authz).where(Agent.id.not_in(existing))
    if candidate_id is not None:
        query = query.where(Agent.id == candidate_id)
    policy = await read_room_publication_policy(db, context.tenant_id)
    term = search.strip().casefold() if search else ""
    if term and policy.mode == "off":
        query = query.where(
            or_(
                func.lower(Agent.name).contains(term, autoescape=True),
                func.lower(Agent.description).contains(term, autoescape=True),
            )
        )
    items: list[RoomAgentCandidate] = []
    selected: dict[UUID, tuple[str, UUID]] = {}
    after: tuple[str, UUID] | None = None
    while len(items) < limit:
        page = query.order_by(func.lower(Agent.name), Agent.id).limit(50)
        if after is not None:
            page = page.where(
                tuple_(func.lower(Agent.name), Agent.id)
                > tuple_(func.lower(after[0]), literal(after[1]))
            )
        rows = (await db.execute(page)).all()
        if not rows:
            break
        after = rows[-1][1], rows[-1][0]
        runnable = await _runnable(rows, context, authz)
        if standalone:
            await db.commit()
        names = await inspect_display_names(policy, (row[1] for row in runnable))
        for agent_id, raw_name, owner_id, _ in runnable:
            name = names[raw_name]
            if name and (not term or policy.mode == "off" or term in name.casefold()):
                selected[agent_id] = raw_name, owner_id
                items.append(RoomAgentCandidate(agent_id=agent_id, display_name=name))
                if len(items) == limit:
                    break
        if len(rows) < 50:
            break
    if standalone:
        await _current_access(db, context, room_id, authz, period, manage=True)
        if selected:
            if rooms_multiplayer(authz):
                await require_room_revocations_clear(
                    db, context, tuple(map(agent_object, selected))
                )
            live_rows = (await db.execute(query.where(Agent.id.in_(selected)))).all()
            current = {
                row[0]: (row[1], row[2]) for row in await _runnable(live_rows, context, authz)
            }
            if current != selected:
                raise GateRejected(GateReason.STALE_POLICY)
    await recheck_display_policy(db, policy)
    return RoomAgentCandidates(items=items)


def _alias(agent_id: UUID) -> str:
    return f"Agent {agent_id.hex[:8]}"


@dataclass(frozen=True, slots=True)
class _LabelSource:
    membership_id: UUID | None
    owner_id: UUID
    name: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _PreparedLabel:
    actor: OrgContext
    room_id: UUID
    agent_id: UUID
    period: UUID | None
    enabled: bool
    policy: GatePolicy
    source: _LabelSource
    display_name: str = field(repr=False)
    seal: bytes = field(default=b"", repr=False)


_LABEL_KEY = secrets.token_bytes(32)


def _label_seal(label: _PreparedLabel) -> bytes:
    scope = [
        str(label.actor.user_id),
        str(label.actor.tenant_id),
        str(label.actor.org_id),
        str(label.room_id),
        str(label.agent_id),
        str(label.period),
        label.enabled,
        label.policy.version,
        str(label.source.membership_id),
        str(label.source.owner_id),
        label.source.name,
        label.display_name,
    ]
    return hmac.digest(_LABEL_KEY, bytes.fromhex(ag_ui_request_digest(scope)), "sha256")


async def prepare_agent_label(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    agent_id: UUID,
    invite: bool,
) -> _PreparedLabel:
    room_id = room.id
    enabled = room_text_commands_available()
    member = await db.scalar(
        select(RoomAgent).where(
            _member_scope(room, context), RoomAgent.agent_id_snapshot == agent_id
        )
    )
    source = None
    if invite:
        rows = await db.execute(_invitees(context, authz).where(Agent.id == agent_id))
        allowed = await _runnable(rows.all(), context, authz)
        if not allowed:
            raise agent_not_found()
        _, raw_name, owner_id, _ = allowed[0]
        source = _LabelSource(None, owner_id, raw_name if enabled else _alias(agent_id))
    elif member is None:
        raise NotFoundError("ROOM_AGENT_NOT_FOUND", "Room agent not found")
    if member is not None:
        source = _LabelSource(member.id, member.agent_owner_id_snapshot, member.agent_name_snapshot)
    if source is None:
        raise NotFoundError("ROOM_AGENT_NOT_FOUND", "Room agent not found")
    policy = await read_room_publication_policy(db, context.tenant_id)
    period = await _period(db, context, room_id, authz)
    await db.commit()
    names = await inspect_display_names(policy, [source.name])
    safe = names[source.name]
    label = _PreparedLabel(
        context,
        room_id,
        agent_id,
        period,
        enabled,
        policy,
        source,
        safe if safe and len(safe) <= 100 else _alias(agent_id),
    )
    return replace(label, seal=_label_seal(label))


async def _approved_name(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    agent_id: UUID,
    label: _PreparedLabel | None,
    source: _LabelSource,
) -> str:
    if label is None:
        # Internal admission callers do not request publication of personal agent labels.
        return _alias(agent_id)
    if (
        not hmac.compare_digest(label.seal, _label_seal(label))
        or label.actor != context
        or label.room_id != room.id
        or label.agent_id != agent_id
        or label.source != source
        or label.enabled != room_text_commands_available()
        or label.period != await _period(db, context, room.id, authz)
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if rooms_multiplayer(authz):
        await require_room_revocations_clear(
            db, context, (f"room:{room.id}", agent_object(agent_id))
        )
    await recheck_display_policy(db, label.policy)
    return label.display_name


async def invite_agent(
    db: AsyncSession,
    context: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    agent_id: UUID,
    role: RoomAgentRole,
    label: _PreparedLabel | None = None,
) -> tuple[RoomAgentOut, bool]:
    scope = _member_scope(room, context)
    rows = await db.execute(
        _invitees(context, authz).where(Agent.id == agent_id).with_for_update(read=True, of=Agent)
    )
    runnable = await _runnable(rows.all(), context, authz)
    if not runnable:
        raise agent_not_found()
    _, raw_name, owner_id, _ = runnable[0]
    membership = await db.scalar(
        select(RoomAgent).where(scope, RoomAgent.agent_id_snapshot == agent_id)
    )
    if membership is not None:
        if membership.agent_id is None or membership.agent_owner_id_snapshot != owner_id:
            raise ConflictError("ROOM_AGENT_UNAVAILABLE", "Remove this membership before inviting")
        if membership.role != role:
            raise ConflictError("ROOM_AGENT_ALREADY_INVITED", "Agent already has a room role")
        source = _LabelSource(
            membership.id, membership.agent_owner_id_snapshot, membership.agent_name_snapshot
        )
        if (
            label
            and label.source.membership_id is None
            and membership.agent_name_snapshot == label.display_name
        ):
            # An identical invite committed this approved snapshot after preflight.
            source = _LabelSource(None, owner_id, raw_name if label.enabled else _alias(agent_id))
        name = await _approved_name(db, context, room, authz, agent_id, label, source)
        return _agent_out(membership, available=True, name=name), False
    name = await _approved_name(
        db,
        context,
        room,
        authz,
        agent_id,
        label,
        _LabelSource(
            None, owner_id, raw_name if room_text_commands_available() else _alias(agent_id)
        ),
    )
    membership = RoomAgent(
        room_id=room.id,
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        agent_id=agent_id,
        agent_id_snapshot=agent_id,
        agent_owner_id_snapshot=owner_id,
        # Only policy-admitted names may be copied from the agent into the shared room.
        agent_name_snapshot=name,
        role=role,
    )
    db.add(membership)
    await db.flush()
    return _agent_out(membership, available=True, name=name), True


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
    label: _PreparedLabel | None = None,
    is_team_lead: bool | None = None,
) -> tuple[RoomAgentOut, bool]:
    membership, available = await _member(db, context, room, authz, agent_id)
    name = await _approved_name(
        db,
        context,
        room,
        authz,
        agent_id,
        label,
        _LabelSource(
            membership.id, membership.agent_owner_id_snapshot, membership.agent_name_snapshot
        ),
    )
    changed = membership.role != role or (
        is_team_lead is not None and membership.is_team_lead != is_team_lead
    )
    if changed:
        if not available:
            raise ConflictError("ROOM_AGENT_UNAVAILABLE", "Room agent is unavailable")
        if is_team_lead is True:
            await db.execute(
                update(RoomAgent)
                .where(
                    _member_scope(room, context),
                    RoomAgent.is_team_lead,
                    RoomAgent.id != membership.id,
                )
                .values(is_team_lead=False)
            )
        if is_team_lead is not None:
            membership.is_team_lead = is_team_lead
        membership.role = role
        await db.flush()
    return _agent_out(membership, available=available, name=name), changed


async def remove_agent(
    db: AsyncSession, context: OrgContext, room: Room, authz: AuthzService, *, agent_id: UUID
) -> None:
    membership, _ = await _member(db, context, room, authz, agent_id)
    await db.delete(membership)
    await db.flush()
