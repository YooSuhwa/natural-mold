"""Publish the office room's visible memberships and outfits for one recipient."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import agent_object
from app.authz.office_access import office_writable
from app.authz.org_context import OrgContext
from app.authz.room_access import (
    authorize_room,
    room_not_found,
    room_permissions,
    rooms_multiplayer,
)
from app.authz.room_agent_scope import live_room_agent_predicate, owned_room_agent_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.models.agent import Agent
from app.models.room import RoomAgent
from app.schemas.office_appearance import (
    AgentOfficeAppearance,
    OfficeAgentMember,
    OfficeRoomRoster,
    SavedOfficeAppearance,
)
from app.services.office_appearance import editable_agents
from app.services.room_authors import load_room_authors


async def read(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID
) -> OfficeRoomRoster:
    writable = await office_writable(db, actor)
    room = await authorize_room(db, actor, room_id, authz=authz)
    name = room.name
    read_only = room.archived_at is not None or not writable
    permissions = await room_permissions(db, actor, room, authz=authz)
    # Historical admissions keep their snapshot name for the text roster. Their
    # agent and outfit must disappear from the scene as soon as the live binding ends.
    members = (
        select(
            RoomAgent.agent_id_snapshot,
            RoomAgent.role,
            RoomAgent.agent_name_snapshot,
            Agent.id,
            Agent.user_id,
            Agent.office_appearance,
            Agent.office_appearance_version,
        )
        .select_from(RoomAgent)
        .outerjoin(Agent, live_room_agent_predicate())
        .where(
            RoomAgent.room_id == room_id,
            RoomAgent.org_id == actor.org_id,
            RoomAgent.tenant_id == actor.tenant_id,
            RoomAgent.member_kind == "moldy_agent",
        )
        .order_by(RoomAgent.agent_id_snapshot)
    )
    if not rooms_multiplayer(authz):
        members = members.where(owned_room_agent_predicate(actor))
    source = (await db.execute(members)).all()
    labels = [row.agent_name_snapshot for row in source if row.id is None]
    if name is not None:
        labels.append(name)
    directory = await load_room_authors(
        db, actor, room, authz, posted_names=labels, permissions=frozenset(permissions)
    )
    current = await authorize_room(db, actor, room_id, authz=authz)
    # Standalone directory publication releases the connection for text inspection.
    # Revalidate office-only inputs (including membership and the outfit version).
    if name != current.name or source != (await db.execute(members)).all():
        raise GateRejected(GateReason.STALE_POLICY)
    live = {
        row.id: row
        for row in source
        if row.id is not None and directory.get("agent", row.id) is not None
    }
    editable = await editable_agents(
        db,
        actor,
        authz,
        room_id,
        {agent_id: row.user_id for agent_id, row in live.items()},
        writable=not read_only,
    )
    latest_permissions = await room_permissions(db, actor, current, authz=authz)
    if "can_view" not in latest_permissions:
        raise room_not_found()
    rooms_enabled = await office_writable(db, actor)
    if latest_permissions != permissions or read_only != (
        current.archived_at is not None or not rooms_enabled
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    return OfficeRoomRoster(
        room_name=directory.inspected_names.get(name) if name is not None else None,
        participants=directory.roster,
        agents=[
            OfficeAgentMember(
                agent_id=row.agent_id_snapshot,
                role=row.role,
                availability="available" if row.id is not None else "unavailable",
            )
            for row in source
            if row.id in live
            or (row.id is None and directory.inspected_names.get(row.agent_name_snapshot))
        ],
        appearances=[
            AgentOfficeAppearance(
                agent_id=agent_id,
                version=row.office_appearance_version,
                appearance=SavedOfficeAppearance.model_validate(row.office_appearance)
                if row.office_appearance is not None
                else None,
                can_edit=agent_object(agent_id) in editable,
            )
            for agent_id, row in live.items()
        ],
        permissions=permissions,
        read_only=read_only,
    )
