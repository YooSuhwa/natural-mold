"""Agent-owned appearance, read through a visible room admission."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import denials
from app.authz.agent_access import agent_object, agents_permissions, is_owner
from app.authz.execution_lock_cursor import ExecutionLockCursor
from app.authz.office_access import office_writable
from app.authz.org_context import OrgContext
from app.authz.organization_execution_prefix import lock_execution_prefix
from app.authz.principal import Principal
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.error_codes import agent_not_found
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.room import RoomAgent
from app.schemas.office_appearance import (
    AgentOfficeAppearance,
    SavedOfficeAppearance,
    SaveOfficeAppearance,
)
from app.services import room_authors, rooms
from app.services.tenants.versioning import etag


async def editable_agents(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    owners: dict[UUID, UUID],
    *,
    writable: bool,
) -> set[str]:
    objects = [agent_object(agent_id) for agent_id in owners]
    await require_room_revocations_clear(db, actor, (f"room:{room_id}", *objects))
    if not writable or not objects:
        return set()
    return set(
        await authz.filter_visible(
            Principal.for_user(actor),
            "can_edit",
            objects,
            legacy=[
                agent_object(agent_id)
                for agent_id, owner in owners.items()
                if owner == actor.user_id
            ],
            consistency="HIGHER_CONSISTENCY",
        )
    )


async def _target(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    agent_id: UUID,
    *,
    for_write: bool,
) -> AgentOfficeAppearance:
    await office_writable(db, actor)
    room = await authorize_room(db, actor, room_id, authz=authz)
    directory = await room_authors.load_room_authors(db, actor, room, authz)
    entry = directory.get("agent", agent_id)
    if entry is None:
        raise room_not_found()

    if for_write:
        await lock_execution_prefix(db, ExecutionLockCursor(), actor)
        room = await authorize_room(db, actor, room_id, for_update=True, authz=authz)
        rooms.require_writable(room)
        period = await db.scalar(
            room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
        )
        if period is None or period != directory.member_periods.get(actor.user_id):
            raise room_not_found()
    query = (
        select(
            Agent.user_id,
            Agent.name,
            Agent.office_appearance,
            Agent.office_appearance_version,
            Agent.updated_at,
        )
        .select_from(RoomAgent)
        .join(Agent, live_room_agent_predicate())
        .where(RoomAgent.room_id == room_id, RoomAgent.agent_id == agent_id)
    )
    if for_write:
        query = query.with_for_update(of=Agent)
    row = (await db.execute(query)).one_or_none()
    if row is None or directory.inspected_names.get(row.name) != entry.display_name:
        raise room_not_found()
    current_policy = await read_room_publication_policy(db, actor.tenant_id)
    if current_policy.version != directory.policy_version:
        raise GateRejected(GateReason.STALE_POLICY)

    rooms_enabled = await office_writable(db, actor)
    can_edit = bool(
        await editable_agents(
            db,
            actor,
            authz,
            room_id,
            {agent_id: row.user_id},
            writable=rooms_enabled and room.archived_at is None,
        )
    )
    if for_write and not can_edit:
        raise denials.permission_required("can_edit", request_access=False)
    saved = row.office_appearance
    return AgentOfficeAppearance(
        agent_id=agent_id,
        version=row.office_appearance_version,
        appearance=SavedOfficeAppearance.model_validate(saved) if saved is not None else None,
        can_edit=can_edit,
        image_etag=etag(row.updated_at) if can_edit else None,
    )


async def read(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, agent_id: UUID
) -> AgentOfficeAppearance:
    return await _target(db, actor, authz, room_id, agent_id, for_write=False)


async def save(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    agent_id: UUID,
    body: SaveOfficeAppearance,
) -> AgentOfficeAppearance:
    await _target(db, actor, authz, room_id, agent_id, for_write=True)
    return await _store(db, agent_id, body)


async def require_room_write(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, agent_id: UUID
) -> None:
    await _target(db, actor, authz, room_id, agent_id, for_write=True)


async def _store(
    db: AsyncSession, agent_id: UUID, body: SaveOfficeAppearance
) -> AgentOfficeAppearance:
    saved = body.appearance.model_dump() if body.appearance is not None else None
    row = (
        await db.execute(
            update(Agent)
            .where(Agent.id == agent_id, Agent.office_appearance_version == body.expected_version)
            .values(
                office_appearance=saved,
                office_appearance_version=Agent.office_appearance_version + 1,
                updated_at=Agent.updated_at,
            )
            .returning(Agent.office_appearance_version, Agent.updated_at)
        )
    ).one_or_none()
    if row is None:
        raise ConflictError(
            "OFFICE_APPEARANCE_CONFLICT", "외형이 변경됐습니다. 최신 모습을 확인해 주세요."
        )
    await db.commit()
    return AgentOfficeAppearance(
        agent_id=agent_id,
        version=row.office_appearance_version,
        appearance=SavedOfficeAppearance.model_validate(saved) if saved is not None else None,
        can_edit=True,
        image_etag=etag(row.updated_at),
    )


async def _can_edit_agent(authz: AuthzService, actor: OrgContext, agent: Agent) -> bool:
    permissions = await agents_permissions(authz, actor, [(agent.id, is_owner(agent, actor))])
    return "can_edit" in permissions.get(agent.id, [])


async def read_agent(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, agent: Agent
) -> AgentOfficeAppearance:
    row = (
        await db.execute(
            select(Agent.office_appearance, Agent.office_appearance_version, Agent.updated_at)
            .where(Agent.id == agent.id, Agent.tenant_id == actor.tenant_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise agent_not_found()
    can_edit = await _can_edit_agent(authz, actor, agent)
    saved = row.office_appearance
    return AgentOfficeAppearance(
        agent_id=agent.id,
        version=row.office_appearance_version,
        appearance=SavedOfficeAppearance.model_validate(saved) if saved is not None else None,
        can_edit=can_edit,
        image_etag=etag(row.updated_at) if can_edit else None,
    )


async def save_agent(
    db: AsyncSession, agent: Agent, body: SaveOfficeAppearance
) -> AgentOfficeAppearance:
    return await _store(db, agent.id, body)
