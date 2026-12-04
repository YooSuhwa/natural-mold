"""Prove the public request anchor and the current recipient of its private work."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, lazyload

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.authz.candidates import granted_resource_ids
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor
from app.authz.room_work_audience import (
    RoomAssignmentSummaryAudience,
    RoomRunDetailAudience,
    require_room_work_audience,
)
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.models.authz import ResourceGrant
from app.models.organization_group import GroupMember
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun

_PROJECTION_IDENTITY = "room_timeline_assignment"


@dataclass(frozen=True, slots=True)
class TimelineWorkSource:
    attempt: RoomAssignment
    request: RoomRequest
    message: RoomMessage
    period_id: UUID
    has_text: bool


async def timeline_work_source(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService,
    policy: GatePolicy | None = None,
    *,
    allow_tombstone: bool = False,
) -> TimelineWorkSource:
    a, r, m = RoomAssignment, RoomRequest, RoomMessage
    row = (
        (
            await db.execute(
                select(a, r, m)
                .join(r, and_(a.request_id == r.id, r.room_id == a.room_id))
                .join(m, and_(r.message_id == m.id, m.room_id == r.room_id))
                .where(
                    a.id == assignment_id,
                    *(model.room_id == room_id for model in (a, r, m)),
                    *(model.org_id == actor.org_id for model in (a, r, m)),
                    *(model.tenant_id == actor.tenant_id for model in (a, r, m)),
                    m.current_version.is_not(None),
                )
                .options(lazyload("*"), defer(m.body, raiseload=True))
                .execution_options(populate_existing=True, identity_token=_PROJECTION_IDENTITY)
            )
        )
        .tuples()
        .one_or_none()
    )
    if row is None:
        raise room_not_found()
    attempt, request, message = row
    grant = await require_room_work_audience(
        db, actor, room_id, RoomAssignmentSummaryAudience(request.id, attempt.id), authz=authz
    )
    from app.services.room_timeline_messages import public_room_message_slot

    current = await public_room_message_slot(
        db,
        actor,
        room_id=room_id,
        message_id=message.id,
        assignment_id=attempt.id,
        policy=policy or await read_room_publication_policy(db, actor.tenant_id),
    )
    if current is None or current[0] != message.current_version:
        raise room_not_found()
    has_text = current[1] in ("posted", "edited")
    if not has_text and not allow_tombstone:
        raise room_not_found()
    return TimelineWorkSource(attempt, request, message, grant.member_period_id, has_text)


async def assignment_detail_authority(
    db: AsyncSession,
    actor: OrgContext,
    attempt: RoomAssignment,
    request: RoomRequest,
    period_id: UUID,
    authz: AuthzService,
) -> str:
    if (request.requester_user_id, request.member_period_id) != (actor.user_id, period_id):
        raise room_not_found()
    state = await load_room_work_actor(
        db, actor, attempt.room_id, attempt.agent_id, authz, include_policy=False
    )
    identity = resolve_agent_run_identity(
        agent_id=state.agent.id,
        agent_owner_user_id=state.agent.user_id,
        runtime_name=state.agent.runtime_name,
        identity_mode=state.agent.identity_mode,
        caller_user_id=None if request.automation_event_id else actor.user_id,
        source=AgentRunSource.TRIGGER if request.automation_event_id else AgentRunSource.CHAT,
    )
    if (
        period_id,
        attempt.room_agent_id,
        attempt.identity_mode,
        attempt.credential_subject_user_id,
    ) != (
        state.period.id,
        state.roster.id,
        identity.identity_mode,
        identity.credential_subject_user_id,
    ):
        raise room_not_found()
    link = RoomAssignmentRun
    run_id = await db.scalar(
        select(link.run_id)
        .where(
            link.assignment_id == attempt.id,
            link.room_id == attempt.room_id,
            link.request_id == request.id,
            link.tenant_id == actor.tenant_id,
            link.org_id == actor.org_id,
        )
        .order_by(link.request_run_number.desc())
        .limit(1)
    )
    if run_id is not None:
        await require_room_work_audience(
            db,
            actor,
            attempt.room_id,
            RoomRunDetailAudience(request.id, attempt.id, run_id),
            authz=authz,
        )
    evidence = [
        actor.user_id,
        period_id,
        attempt.id,
        state.roster.id,
        state.agent.user_id,
        identity.identity_mode,
        identity.credential_subject_user_id,
    ]
    if state.agent.user_id != actor.user_id:
        grant = ResourceGrant
        group = GroupMember
        granted = (
            granted_resource_ids("agent", actor)
            .with_only_columns(
                grant.id,
                grant.principal_type,
                grant.principal_id,
                grant.relation,
                grant.granted_at,
                grant.expires_at,
                group.added_at,
            )
            .outerjoin(
                group,
                and_(
                    grant.principal_type == "group",
                    group.group_id == grant.principal_id,
                    private_scope_predicate(group, actor),
                ),
            )
            .where(
                grant.resource_id == state.agent.id,
                grant.org_id == actor.org_id,
                grant.relation.in_(("consumer", "viewer", "editor", "manager")),
                or_(grant.condition_name.is_(None), grant.condition_name == "non_expired_grant"),
                or_(grant.expires_at.is_(None), grant.expires_at > datetime.now(UTC)),
            )
            .order_by(grant.id)
        )
        for row in (await db.execute(granted)).tuples():
            evidence.extend(str(value) for value in row)
    return hashlib.sha256("|".join(map(str, evidence)).encode()).hexdigest()


async def authorize_assignment_detail(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    assignment_id: UUID,
    authz: AuthzService,
) -> str:
    work = await timeline_work_source(db, actor, room_id, assignment_id, authz)
    return await assignment_detail_authority(
        db, actor, work.attempt, work.request, work.period_id, authz
    )
