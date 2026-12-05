"""Agent-owned appearance, read through a visible room admission."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import denials
from app.authz.agent_access import agent_object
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
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.room import RoomAgent
from app.schemas.office_appearance import (
    AgentOfficeAppearance,
    SavedOfficeAppearance,
    SaveOfficeAppearance,
)
from app.services import room_authors, rooms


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

    # The directory inspects roster names outside its transaction. Reacquire the
    # same lock order as removal/revocation before relying on the target for a save.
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
        select(Agent.user_id, Agent.name, Agent.office_appearance, Agent.office_appearance_version)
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
    saved = body.appearance.model_dump() if body.appearance is not None else None
    version = await db.scalar(
        update(Agent)
        .where(Agent.id == agent_id, Agent.office_appearance_version == body.expected_version)
        .values(
            office_appearance=saved,
            office_appearance_version=Agent.office_appearance_version + 1,
            # The office revision does not invalidate the agent's builder or avatar revision.
            updated_at=Agent.updated_at,
        )
        .returning(Agent.office_appearance_version)
    )
    if version is None:
        raise ConflictError(
            "OFFICE_APPEARANCE_CONFLICT", "외형이 변경됐습니다. 최신 모습을 확인해 주세요."
        )
    await db.commit()
    return AgentOfficeAppearance(
        agent_id=agent_id,
        version=version,
        appearance=SavedOfficeAppearance.model_validate(saved) if saved is not None else None,
        can_edit=True,
    )
