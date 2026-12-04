"""Live requester and room-agent checks shared by admission and hidden execution."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, load_only

from app.authz import denials
from app.authz.candidates import granted_resource_ids
from app.authz.client import AuthzUnavailable
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.revocation_overlay import blocked_objects
from app.authz.room_access import room_not_found, rooms_multiplayer
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.room_membership import effective_room_role
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, Effective, effective_setting
from app.models.agent import Agent
from app.models.authz import AuthzRevocation, ResourceGrant
from app.models.organization import Organization
from app.models.room import Room, RoomAgent, RoomMemberPeriod

_AUTHORITY_PROJECTION = "room_work_authority"


@dataclass(frozen=True, slots=True)
class RoomWorkActor:
    actor: OrgContext
    room: Room
    period: RoomMemberPeriod
    roster: RoomAgent
    agent: Agent
    setting: Effective
    authz_epoch: int


def require_room_writable(state: RoomWorkActor, *, draining: bool = False) -> None:
    if state.room.archived_at or (state.setting.value is not True and not draining):
        raise AppError("ROOM_READ_ONLY", "현재 이 룸에서 작업을 시작할 수 없습니다.", 403)


async def require_room_revocations_clear(
    db: AsyncSession, actor: OrgContext, objects: tuple[str, ...]
) -> None:
    principal = Principal.for_user(actor)
    # Check markers in this transaction. A freshly committed revocation must also veto
    # work in another replica before that process refreshes the overlay's pending hint.
    markers = await db.execute(
        select(AuthzRevocation.scope, AuthzRevocation.subject, AuthzRevocation.object).where(
            AuthzRevocation.org_id == actor.org_id,
            AuthzRevocation.finalized_at.is_(None),
            or_(AuthzRevocation.subject == principal.fga(), AuthzRevocation.object.in_(objects)),
        )
    )
    if blocked_objects(markers.tuples().all(), principal, objects):
        # A group change can mark the whole room while this person's independent
        # access remains live. A delayed projection may suspend, never settle, work.
        raise denials.authz_unavailable()


async def _require_rights(
    db: AsyncSession,
    actor: OrgContext,
    room: Room,
    agent: Agent,
    service: AuthzService,
    *,
    local_only: bool,
) -> None:
    if not rooms_multiplayer(service):
        if room.user_id != actor.user_id or agent.user_id != actor.user_id:
            raise room_not_found()
        return
    if await effective_room_role(db, actor, room.id, confirmed_only=True) is None:
        raise room_not_found()

    if agent.user_id != actor.user_id:
        grant = ResourceGrant
        active_agent_grants = granted_resource_ids("agent", actor).where(
            grant.resource_id == agent.id,
            grant.org_id == actor.org_id,
            grant.relation.in_(("consumer", "viewer", "editor", "manager")),
            or_(grant.condition_name.is_(None), grant.condition_name == "non_expired_grant"),
            or_(grant.expires_at.is_(None), grant.expires_at > datetime.now(UTC)),
        )
        if not await db.scalar(select(active_agent_grants.exists())):
            raise room_not_found()
    principal = Principal.for_user(actor)
    room_object, agent_object = f"room:{room.id}", f"agent:{agent.id}"
    objects = (room_object, agent_object)
    await require_room_revocations_clear(db, actor, objects)
    if local_only:
        return
    required = [("can_view", room_object), ("can_request", room_object), ("can_run", agent_object)]
    try:
        answers = await service.batch_check(principal, required, consistency="HIGHER_CONSISTENCY")
    except AuthzUnavailable as error:
        raise denials.authz_unavailable() from error
    if not all(answers.get(item, False) for item in required):
        await require_room_revocations_clear(db, actor, objects)
        raise room_not_found()


async def load_room_work_actor(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    agent_id: UUID,
    service: AuthzService,
    *,
    local_only: bool = False,
    include_policy: bool = True,
) -> RoomWorkActor:
    try:
        current = await resolve_private_actor(
            db, PrivateResourceActor(actor.user_id, actor.org_id, actor.tenant_id)
        )
    except AppError as error:
        if error.status in (403, 404):
            raise room_not_found() from error
        raise
    setting = await effective_setting(db, PROJECTS_ROOMS, current)
    if setting.reason == "operator_stop":
        raise room_not_found()
    stamp = datetime.now(UTC)
    row = (
        (
            await db.execute(
                select(Room, RoomAgent, Agent, RoomMemberPeriod, Organization.authz_epoch)
                .join(Organization, Organization.id == Room.org_id)
                .join(RoomAgent, RoomAgent.room_id == Room.id)
                .join(Agent, live_room_agent_predicate())
                .join(RoomMemberPeriod, RoomMemberPeriod.room_id == Room.id)
                .where(
                    Room.id == room_id,
                    Room.org_id == current.org_id,
                    Room.tenant_id == current.tenant_id,
                    Room.deleted_at.is_(None),
                    RoomAgent.org_id == current.org_id,
                    RoomAgent.tenant_id == current.tenant_id,
                    RoomAgent.agent_id_snapshot == agent_id,
                    RoomAgent.member_kind == "moldy_agent",
                    RoomAgent.remote_ref.is_(None),
                    RoomMemberPeriod.tenant_id == current.tenant_id,
                    RoomMemberPeriod.org_id == current.org_id,
                    RoomMemberPeriod.user_id == current.user_id,
                    RoomMemberPeriod.joined_at <= stamp,
                    RoomMemberPeriod.ended_at.is_(None),
                    or_(
                        RoomMemberPeriod.valid_until.is_(None), RoomMemberPeriod.valid_until > stamp
                    ),
                )
                .options(
                    lazyload("*"),
                    load_only(
                        Room.id,
                        Room.org_id,
                        Room.tenant_id,
                        Room.user_id,
                        Room.archived_at,
                        Room.work_generation,
                        Room.deleted_at,
                    ),
                    load_only(
                        Agent.id,
                        Agent.org_id,
                        Agent.tenant_id,
                        Agent.user_id,
                        Agent.identity_mode,
                        Agent.runtime_name,
                        Agent.model_id,
                        Agent.name,
                    ),
                    load_only(
                        RoomAgent.id,
                        RoomAgent.org_id,
                        RoomAgent.tenant_id,
                        RoomAgent.room_id,
                        RoomAgent.agent_id,
                        RoomAgent.agent_id_snapshot,
                        RoomAgent.agent_owner_id_snapshot,
                    ),
                    load_only(
                        RoomMemberPeriod.id,
                        RoomMemberPeriod.user_id,
                        RoomMemberPeriod.room_id,
                        RoomMemberPeriod.org_id,
                        RoomMemberPeriod.tenant_id,
                    ),
                )
                .execution_options(
                    identity_token=_AUTHORITY_PROJECTION, populate_existing=True, autoflush=False
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if row is None:
        raise room_not_found()
    room, roster, agent, period, epoch = row
    from app.approvals.emergency import stop_for_agent

    if await stop_for_agent(db, tenant_id=current.tenant_id, agent_id=agent_id):
        raise room_not_found()
    await _require_rights(db, current, room, agent, service, local_only=local_only)
    if include_policy:
        await db.refresh(agent, attribute_names=["runtime_policy"])
    return RoomWorkActor(current, room, period, roster, agent, setting, epoch)
