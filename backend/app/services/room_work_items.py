"""Project work queues and their counts through the recipient's current Room permissions."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_work_audience import RoomPostAudience, require_room_work_audience
from app.conversation_gate.room_text import room_text_commands_available
from app.exceptions import AppError
from app.models.room import Room
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_work_items import (
    RoomProposalExecution,
    RoomProposalPreview,
    RoomRoutingChoices,
    RoomRoutingThread,
    RoomWorkItem,
    RoomWorkItemPage,
    WorkGroup,
    WorkKind,
)
from app.services.room_file_publications import publishable_file_ids
from app.services.room_journal import journal_watermark
from app.services.room_result_projection import publishable_result_ids
from app.services.room_task_controls import RoomConfirm, authorize_task_control
from app.services.room_timeline_assignments import (
    current_approval_for_work,
    current_wait_candidates,
    project_current_wait,
)
from app.services.room_timeline_messages import room_work_message_label
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope
from app.services.room_timeline_work_scope import assignment_detail_authority, timeline_work_source
from app.services.room_work_command_scope import WorkScope
from app.services.room_work_commands import current_proposal_terms


class _Connection(BaseModel):
    kind: Literal["tool", "mcp_server", "skill"]


class _ActorTerms(BaseModel):
    identity_mode: Literal["fixed", "per_user"]
    models: list[dict]
    connections: list[_Connection]


class _ProposalTerms(BaseModel):
    actors: list[_ActorTerms]
    estimated_cost_usd: Literal[0] | None
    request_max_cost_usd: str | None


def _proposal_preview(scope: RoomTimelineScope, agent_id: UUID, terms: dict) -> RoomProposalPreview:
    consent = _ProposalTerms.model_validate(terms)
    execution = []
    for actor in consent.actors:
        kinds = [resource.kind for resource in actor.connections]
        execution.append(
            RoomProposalExecution(
                identity_mode=actor.identity_mode,
                models=len(actor.models),
                tools=kinds.count("tool"),
                mcp_servers=kinds.count("mcp_server"),
                skills=kinds.count("skill"),
            )
        )
    return RoomProposalPreview(
        target=scope.directory.author("agent", agent_id),
        execution=execution,
        zero_cost=consent.estimated_cost_usd == 0,
        max_cost_usd=consent.request_max_cost_usd,
    )


async def work_items(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    group: WorkGroup,
    offset: int,
    limit: int,
    proposal_id: UUID | None = None,
    *,
    kind: Literal["approval"] | None = None,
) -> RoomWorkItemPage:
    scope.require_actor(actor)
    room_id = scope.room_id
    a, q, t = RoomAssignment, RoomRequest, RoomTask
    query = (
        select(t, q, a, Room.work_generation)
        .join(q, and_(q.id == t.request_id, q.room_id == t.room_id))
        .join(Room, Room.id == q.room_id)
        .outerjoin(a, and_(a.task_id == t.id, a.room_id == t.room_id, a.is_current.is_(True)))
        .where(t.tenant_id == actor.tenant_id, t.org_id == actor.org_id, t.room_id == room_id)
        .order_by(q.created_at, q.id, t.created_at, t.id)
    )
    if proposal_id is not None:
        if group != "decisions":
            return RoomWorkItemPage(group=group, total=0, items=[])
        query = query.where(
            t.id.in_(
                select(RoomWorkCommand.task_id).where(
                    RoomWorkCommand.id == proposal_id,
                    RoomWorkCommand.room_id == scope.room_id,
                    RoomWorkCommand.tenant_id == actor.tenant_id,
                    RoomWorkCommand.org_id == actor.org_id,
                    RoomWorkCommand.status == "proposed",
                )
            )
        )
    if kind == "approval":
        if group != "decisions" or proposal_id is not None:
            return RoomWorkItemPage(group=group, total=0, items=[])
        pending = current_wait_candidates(actor, scope).with_only_columns(RoomEvent.assignment_id)
        query = query.where(
            a.status == "waiting",
            a.id.in_(pending.where(RoomEvent.kind == "approval.status")),
        )
    if group == "unassigned":
        query = query.where(
            a.id.is_(None),
            q.plan_state.is_(None) | (q.plan_state == "stopped"),
            q.routing_disposition.is_(None) | (q.routing_disposition == "open"),
        )
    elif group == "waiting":
        query = query.where(a.status.in_(("queued", "waiting")))
    else:
        query = query.where(
            q.requester_user_id == actor.user_id, q.member_period_id == scope.period_id
        )
    horizon = await journal_watermark(db, actor, room_id=room_id)
    found: dict[tuple[WorkKind, UUID], RoomWorkItem] = {}
    for task, request, attempt, generation in (await db.execute(query)).tuples():
        try:
            items = await _task_items(
                db,
                actor,
                scope,
                group,
                WorkScope(task, request, attempt, scope.period_id, generation),
                horizon,
                kind=kind,
            )
        except AppError as exc:
            if exc.status not in (403, 404, 409, 422):
                raise
            continue
        for item in items:
            if kind is not None and item.kind != kind:
                continue
            if proposal_id and (item.kind != "proposal" or item.target_id != proposal_id):
                continue
            found.setdefault((item.kind, item.target_id), item)
    return RoomWorkItemPage(
        group=group, total=len(found), items=list(found.values())[offset : offset + limit]
    )


async def _task_items(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    group: WorkGroup,
    work: WorkScope,
    through: int,
    *,
    kind: Literal["approval"] | None = None,
) -> list[RoomWorkItem]:
    task, request, attempt = work.task, work.request, work.current
    room = scope.room_id
    detail = False
    label = await room_work_message_label(db, scope, request.message_id)
    if label is None:
        return []
    if attempt is None:
        grant = await require_room_work_audience(
            db, actor, room, RoomPostAudience(request.message_id), authz=scope.authz
        )
        if grant.member_period_id != scope.period_id:
            return []
    else:
        source = await timeline_work_source(db, actor, room, attempt.id, scope.authz, scope.policy)
        if source.period_id != scope.period_id:
            return []
        if (request.requester_user_id, request.member_period_id) == (
            actor.user_id,
            scope.period_id,
        ):
            try:
                await assignment_detail_authority(
                    db, actor, attempt, request, scope.period_id, scope.authz
                )
                detail = True
            except AppError as exc:
                if exc.status not in (403, 404):
                    raise

    def item(kind: WorkKind, target: UUID) -> RoomWorkItem:
        return RoomWorkItem(
            kind=kind,
            target_id=target,
            thread_id=label[0],
            message_label=label[1],
            message_id=request.message_id,
            request_id=request.id,
            task_id=task.id,
            assignment_id=attempt.id if attempt else None,
            assignee=scope.directory.author("agent", attempt.agent_id) if attempt else None,
            attempt_no=attempt.attempt_no if attempt else None,
            detail_allowed=detail,
        )

    if kind == "approval":
        if not detail or attempt is None or attempt.request_id != request.id:
            return []
        approval = await current_approval_for_work(
            db, actor, scope, assignment_id=attempt.id, request_id=request.id, through=through
        )
        return [item("approval", approval)] if approval is not None else []

    if group == "unassigned":
        pending = item("unassigned", request.id)
        pending.can_build_agent = (
            task.initial_room_agent_id is None
            and request.routing_disposition == "open"
            and scope.writable
            and "can_manage_agents" in scope.permissions
        )
        if (
            task.initial_room_agent_id is None
            and scope.writable
            and "can_request" in scope.permissions
            and (request.requester_user_id, request.member_period_id)
            == (actor.user_id, scope.period_id)
        ):
            routing = RoomRoutingChoices(
                candidate_ids=sorted(
                    p.id for p in scope.directory.roster if p.kind == "agent" and p.can_request
                ),
                can_invite="can_manage_agents" in scope.permissions,
            )
            verdict = request.routing_verdict or {}
            if (
                request.routing_disposition == "open"
                and request.plan_state is None
                and len(routing.candidate_ids) > 1
            ):
                from app.services.room_timeline_messages import routing_request_text

                routing.can_request_opinions = bool(
                    await routing_request_text(db, scope, request.message_id, request.input_version)
                )
            routing.no_action_suggested = (
                verdict.get("visibility") == scope.visibility_digest
                and verdict.get("kind") == "no_action"
            )
            if verdict.get("visibility") == scope.visibility_digest and verdict.get("kind") in (
                "assign",
                "suggest",
                "existing_task",
            ):
                routing.recommended_id = next(
                    (
                        agent
                        for agent in routing.candidate_ids
                        if str(agent) == verdict.get("candidate")
                    ),
                    None,
                )
                if routing.recommended_id and verdict.get("plan") and request.plan_state is None:
                    from app.schemas.room_collaboration import RoomCollaborationPlan
                    from app.services.room_collaboration import plan_token

                    plan = RoomCollaborationPlan.model_validate(verdict["plan"])
                    if plan.participants <= set(routing.candidate_ids):
                        routing.plan, routing.plan_token = plan, plan_token(request)
                if routing.recommended_id and verdict.get("kind") == "existing_task":
                    previous = await db.scalar(
                        select(RoomRequest.message_id)
                        .select_from(RoomTask)
                        .join(RoomRequest, RoomTask.request_id == RoomRequest.id)
                        .join(RoomAssignment, RoomAssignment.task_id == RoomTask.id)
                        .where(
                            RoomTask.id == UUID(verdict["task"]),
                            RoomTask.room_id == scope.room_id,
                            RoomRequest.requester_user_id == actor.user_id,
                            RoomRequest.member_period_id == scope.period_id,
                            RoomAssignment.is_current.is_(True),
                            RoomAssignment.agent_id == routing.recommended_id,
                            RoomAssignment.status.in_(
                                ("queued", "running", "waiting", "completed")
                            ),
                        )
                    )
                    if previous and (source := await room_work_message_label(db, scope, previous)):
                        routing.existing_task_id = UUID(verdict["task"])
                        routing.existing_thread = RoomRoutingThread(
                            thread_id=source[0], message_id=previous
                        )
            pending.routing_choices = routing
        return [pending]
    if group == "waiting" and attempt:
        return [item("queued" if attempt.status == "queued" else "waiting", attempt.id)]
    if group != "decisions" or scope.archived:
        return []
    choices: list[RoomWorkItem] = []
    if attempt and attempt.wait_reason == "result_unknown":
        await authorize_task_control(
            db,
            actor,
            room,
            RoomConfirm(
                operation="room_confirm",
                clientRequestId=attempt.id,
                taskId=task.id,
                expectedAssignmentId=attempt.id,
                decision="failure",
            ),
            authz=scope.authz,
            replay=False,
        )
        unknown = item("result_unknown", attempt.id)
        try:
            await authorize_task_control(
                db,
                actor,
                room,
                RoomConfirm(
                    operation="room_confirm",
                    clientRequestId=attempt.id,
                    taskId=task.id,
                    expectedAssignmentId=attempt.id,
                    decision="retry",
                ),
                authz=scope.authz,
                replay=False,
            )
            unknown.can_retry = True
        except AppError as exc:
            if exc.status not in (403, 404, 409, 422):
                raise
        choices.append(unknown)
    if attempt and detail:
        if attempt.status == "waiting":
            private = await timeline_scope(
                db, actor, room_id=room, assignment_id=attempt.id, authz=scope.authz
            )
            wait = await project_current_wait(db, actor, private, through=through)
            if wait and wait.wait_reason in ("question", "approval", "connection"):
                choices.append(item(wait.wait_reason, wait.id))
        if scope.writable and room_text_commands_available():
            async for result in publishable_result_ids(
                db, actor, room_id=room, assignment_id=attempt.id, authz=scope.authz
            ):
                choices.append(item("result_review", result))
            for file_id in await publishable_file_ids(
                db,
                actor,
                room_id=room,
                assignment_id=attempt.id,
                authz=scope.authz,
                exact_attempt=True,
            ):
                choices.append(item("file_review", file_id))
    if scope.writable:
        proposals = await db.scalars(
            select(RoomWorkCommand)
            .where(
                RoomWorkCommand.room_id == room,
                RoomWorkCommand.task_id == task.id,
                RoomWorkCommand.request_id == request.id,
                RoomWorkCommand.status == "proposed",
                RoomWorkCommand.expires_at > datetime.now(UTC),
            )
            .order_by(RoomWorkCommand.created_at, RoomWorkCommand.id)
        )
        for proposal in proposals:
            try:
                terms = await current_proposal_terms(db, work, proposal, scope.authz)
            except AppError as exc:
                if exc.status in (403, 404, 409, 422):
                    continue
                raise
            if proposal.target_agent_id is not None:
                decision = item("proposal", proposal.id)
                decision.proposal = _proposal_preview(scope, proposal.target_agent_id, terms)
                choices.append(decision)
    return choices
