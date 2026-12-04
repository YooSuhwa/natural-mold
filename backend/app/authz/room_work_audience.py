"""Decide who may receive a room fact without selecting its content or issuing execution rights."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_execution_actor import load_room_work_actor, require_room_revocations_clear
from app.authz.room_execution_scope import room_context_for_approval, room_context_for_question
from app.authz.room_physical_source import matches_room_source
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.room import RoomMemberPeriod
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomExecutionBinding
from app.models.room_work_wait import RoomQuestionWait


@dataclass(frozen=True, slots=True)
class RoomPostAudience:
    message_id: UUID


@dataclass(frozen=True, slots=True)
class RoomAssignmentSummaryAudience:
    """Only the coarse status of work originating in a retained public request."""

    request_id: UUID
    assignment_id: UUID


@dataclass(frozen=True, slots=True)
class RoomWaitAudience:
    request_id: UUID
    assignment_id: UUID
    wait_id: UUID
    kind: Literal["approval", "question", "connection"]


@dataclass(frozen=True, slots=True)
class RoomRunDetailAudience:
    request_id: UUID
    assignment_id: UUID
    run_id: UUID


type RoomWorkAudience = (
    RoomPostAudience | RoomAssignmentSummaryAudience | RoomWaitAudience | RoomRunDetailAudience
)


@dataclass(frozen=True, slots=True)
class RoomAudienceGrant:
    """A point-in-time decision. Readers must recheck it for each delivery or replay."""

    kind: Literal["post", "assignment_summary", "wait", "run_detail"]
    member_period_id: UUID


def _public_post(actor: OrgContext, room_id: UUID) -> Select[tuple[UUID]]:
    message, author_period = RoomMessage, RoomMemberPeriod
    # RoomMessage is the room-visible human post. Staged rows without the
    # producer's admission stamp are not public anchors. No private runtime
    # output, including fixed-identity output, is itself a RoomMessage.
    return (
        select(message.id)
        .join(
            author_period,
            and_(
                author_period.id == message.member_period_id,
                author_period.room_id == message.room_id,
                author_period.tenant_id == message.tenant_id,
                author_period.org_id == message.org_id,
                author_period.user_id == message.author_user_id,
            ),
        )
        .where(
            message.room_id == room_id,
            message.tenant_id == actor.tenant_id,
            message.org_id == actor.org_id,
            func.length(message.body_digest) == 64,
            func.length(message.policy_version) > 0,
            func.length(message.detector_version) > 0,
        )
    )


async def _require_wait(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    period_id: UUID,
    target: RoomWaitAudience,
    authz: AuthzService,
) -> None:
    if target.kind == "approval":
        row = ApprovalRequest
        live = select(row.id).where(
            row.id == target.wait_id,
            row.room_assignment_id == target.assignment_id,
            row.tenant_id == actor.tenant_id,
            row.org_id == actor.org_id,
            row.decider_user_id == actor.user_id,
            row.status == "pending",
            row.decided_at.is_(None),
            row.expires_at > datetime.now(UTC),
        )
        resolve = room_context_for_approval
    elif target.kind in ("question", "connection"):
        wait = RoomQuestionWait
        live = select(wait.id).where(
            wait.id == target.wait_id,
            wait.assignment_id == target.assignment_id,
            wait.room_id == room_id,
            wait.request_id == target.request_id,
            wait.tenant_id == actor.tenant_id,
            wait.org_id == actor.org_id,
            wait.target_user_id == actor.user_id,
            wait.status == "pending",
            wait.decided_at.is_(None),
            wait.kind == target.kind,
            wait.expires_at > datetime.now(UTC),
        )
        resolve = room_context_for_question
    else:
        raise room_not_found()
    if not await db.scalar(select(live.exists())):
        raise room_not_found()
    proof = await resolve(db, target.wait_id, actor=actor, stage="decision", authz=authz)
    if (proof.room_id, proof.request_id, proof.assignment_id, proof.member_period_id) != (
        room_id,
        target.request_id,
        target.assignment_id,
        period_id,
    ):
        raise room_not_found()


async def _require_run_detail(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    period_id: UUID,
    target: RoomRunDetailAudience,
    authz: AuthzService,
) -> None:
    a, r, link, b, c, run = (
        RoomAssignment,
        RoomRequest,
        RoomAssignmentRun,
        RoomExecutionBinding,
        Conversation,
        ConversationRun,
    )
    # Historical attempts remain addressable by their original physical run,
    # even if a later attempt reused the same hidden conversation.
    statement = (
        select(
            a.agent_id,
            a.room_agent_id,
            a.identity_mode,
            a.credential_subject_user_id,
            run.resource_owner_user_id,
            r.automation_event_id,
        )
        .select_from(link)
        .join(a, and_(a.id == link.assignment_id, a.binding_id == link.binding_id))
        .join(r, r.id == a.request_id)
        .join(b, b.id == link.binding_id)
        .join(c, c.id == b.conversation_id)
        .join(run, run.id == link.run_id)
        .where(
            link.run_id == target.run_id,
            a.id == target.assignment_id,
            r.id == target.request_id,
            r.member_period_id == period_id,
            r.requester_user_id == actor.user_id,
            *(m.room_id == room_id for m in (a, r, b, link)),
            *(m.org_id == actor.org_id for m in (a, r, b, link, c, run)),
            *(m.tenant_id == actor.tenant_id for m in (a, r, b, link, c, run)),
            b.request_id == r.id,
            link.request_id == r.id,
            b.task_id == a.task_id,
            link.task_id == a.task_id,
            b.room_agent_id == a.room_agent_id,
            b.agent_id == a.agent_id,
            b.requester_user_id == actor.user_id,
            b.conversation_source == ROOM_SOURCE,
            c.source == ROOM_SOURCE,
            c.user_id == actor.user_id,
            c.agent_id == a.agent_id,
            run.conversation_id == c.id,
            link.conversation_id == c.id,
            run.parent_run_id.is_not_distinct_from(link.parent_run_id),
            run.agent_id == a.agent_id,
            run.user_id == actor.user_id,
            matches_room_source(),
            ((run.source == "chat") & run.parent_run_id.is_(None))
            | ((run.source == "resume") & run.parent_run_id.is_not(None)),
            run.credential_subject_user_id == a.credential_subject_user_id,
            run.on_behalf_of_user_id == a.credential_subject_user_id,
            run.runtime_policy_hash == a.policy_hash,
            c.runtime_policy_hash == a.policy_hash,
            run.runtime_policy_version == a.policy_version,
            c.runtime_policy_version == a.policy_version,
        )
    )
    record = (await db.execute(statement)).tuples().one_or_none()
    if record is None:
        raise room_not_found()
    agent_id, roster_id, mode, subject_id, owner_id, automation_id = record
    state = await load_room_work_actor(db, actor, room_id, agent_id, authz, include_policy=False)
    identity = resolve_agent_run_identity(
        agent_id=agent_id,
        agent_owner_user_id=state.agent.user_id,
        runtime_name=state.agent.runtime_name,
        identity_mode=state.agent.identity_mode,
        caller_user_id=None if automation_id else actor.user_id,
        source=AgentRunSource.TRIGGER if automation_id else AgentRunSource.CHAT,
    )
    if (
        state.period.id,
        state.roster.id,
        identity.identity_mode,
        identity.credential_subject_user_id,
        identity.agent_owner_user_id,
    ) != (
        period_id,
        roster_id,
        mode,
        subject_id,
        owner_id,
    ):
        raise room_not_found()


async def require_room_work_audience(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    target: RoomWorkAudience,
    *,
    authz: AuthzService | None = None,
) -> RoomAudienceGrant:
    service = authz or current_authz()
    try:
        await authorize_room(db, actor, room_id, access="read", authz=service)
    except AppError as error:
        if error.status in (403, 404):
            raise room_not_found() from error
        raise
    multiplayer = rooms_multiplayer(service)
    period_id = await db.scalar(room_execution_period(actor, room_id, multiplayer=multiplayer))
    if period_id is None:
        raise room_not_found()
    if multiplayer and isinstance(target, (RoomPostAudience, RoomAssignmentSummaryAudience)):
        await require_room_revocations_clear(db, actor, (f"room:{room_id}",))
    if isinstance(target, RoomPostAudience):
        query = _public_post(actor, room_id).where(RoomMessage.id == target.message_id)
        if await db.scalar(select(query.exists())):
            return RoomAudienceGrant("post", period_id)
    elif isinstance(target, RoomAssignmentSummaryAudience):
        r, t, a, m = RoomRequest, RoomTask, RoomAssignment, RoomMessage
        query = (
            _public_post(actor, room_id)
            .join(r, r.message_id == m.id)
            .join(t, t.request_id == r.id)
            .join(a, a.task_id == t.id)
            .where(
                r.id == target.request_id,
                a.id == target.assignment_id,
                a.request_id == r.id,
                ~select(RoomPeerDelegation.id)
                .where(RoomPeerDelegation.child_task_id == t.id)
                .exists()
                | ((r.requester_user_id == actor.user_id) & (r.member_period_id == period_id)),
                r.requester_user_id == m.author_user_id,
                r.member_period_id == m.member_period_id,
                *(model.room_id == room_id for model in (r, t, a)),
                *(model.tenant_id == actor.tenant_id for model in (r, t, a)),
                *(model.org_id == actor.org_id for model in (r, t, a)),
            )
        )
        if await db.scalar(select(query.exists())):
            return RoomAudienceGrant("assignment_summary", period_id)
    elif isinstance(target, RoomWaitAudience):
        await _require_wait(db, actor, room_id, period_id, target, service)
        return RoomAudienceGrant("wait", period_id)
    elif isinstance(target, RoomRunDetailAudience):
        await _require_run_detail(db, actor, room_id, period_id, target, service)
        return RoomAudienceGrant("run_detail", period_id)
    raise room_not_found()
