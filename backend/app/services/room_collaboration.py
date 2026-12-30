"""Assign an admitted Room plan under the original requester's current authority."""

from collections.abc import Collection
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_modes import DELEGATION
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.decisions import GateReason, GateRejected
from app.guardrails.policy import tool_risk_from_settings
from app.models.agent import Agent
from app.models.organization import Tenant
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.schemas.room_authors import RoomRosterEntry
from app.schemas.room_collaboration import RoomCollaborationPlan, RoomPlanStep
from app.schemas.room_timeline import RoomPlanProgress
from app.services.room_timeline_scope import RoomTimelineScope
from app.services.room_work_budget import check_assignment_budget
from app.services.room_work_command_scope import stale
from app.services.room_work_consent import consent_terms
from app.tools.keys import agent_ref


def plan_token(request: RoomRequest) -> str:
    verdict = request.routing_verdict or {}
    return recovery_digest(
        request.tenant_id,
        "room-proposed-plan",
        [
            str(request.id),
            str(request.member_period_id),
            request.input_version,
            verdict.get("visibility"),
            verdict.get("profile"),
            verdict.get("plan"),
        ],
    )


def checked_step(request: RoomRequest, receipt: RoomWorkCommand) -> RoomPlanStep:
    verdict = request.routing_verdict or {}
    plan = RoomCollaborationPlan.model_validate(verdict.get("plan"))
    steps = (*plan.parallel, *plan.following)
    index = receipt.snapshot.get("plan_step")
    if (
        type(index) is not int
        or not 0 <= index < len(steps)
        or receipt.client_request_id != uuid5(request.id, f"plan-step:{index}")
        or receipt.target_agent_id != steps[index].agent_id
        or receipt.actor_user_id != request.requester_user_id
    ):
        raise stale()
    return steps[index]


async def planned_step(
    db: AsyncSession, request_id: UUID, assignment_id: UUID
) -> RoomPlanStep | None:
    planned = await planned_steps(db, request_id, [assignment_id])
    return planned[assignment_id][0] if planned else None


async def planned_steps(
    db: AsyncSession, request_id: UUID, assignment_ids: Collection[UUID]
) -> dict[UUID, tuple[RoomPlanStep, str | None]]:
    """The step of each planned attempt and the role its agent had when it got the step."""
    request = await db.get_one(RoomRequest, request_id)
    if request.plan_state is None:
        return {}
    receipts = await db.scalars(
        select(RoomWorkCommand).where(
            RoomWorkCommand.request_id == request.id,
            RoomWorkCommand.room_id == request.room_id,
            RoomWorkCommand.result_assignment_id.in_(assignment_ids),
            RoomWorkCommand.status == "applied",
            RoomWorkCommand.operation == "reassign",
            RoomWorkCommand.actor_user_id == request.requester_user_id,
        )
    )
    steps: dict[UUID, tuple[RoomPlanStep, str | None]] = {}
    for receipt in receipts:
        if receipt.result_assignment_id and receipt.snapshot.get("plan_step") is not None:
            role = receipt.snapshot.get("role")
            step = checked_step(request, receipt)
            steps[receipt.result_assignment_id] = step, role if isinstance(role, str) else None
    return steps


async def plan_progress(
    db: AsyncSession,
    request: RoomRequest,
    assignment_id: UUID,
    *,
    through_seq: int | None = None,
    can_publish: bool = False,
) -> RoomPlanProgress | None:
    if request.plan_state is None:
        return None
    step = await planned_step(db, request.id, assignment_id)
    if step is None:
        return None
    verdict = request.routing_verdict or {}
    plan = RoomCollaborationPlan.model_validate(verdict["plan"])
    run = verdict.get("plan_run") or {}
    state = request.plan_state
    completed_after = run.get("completed_after_seq")
    if (
        state == "completed"
        and through_seq is not None
        and type(completed_after) is int
        and through_seq <= completed_after
    ):
        state = "running"
    output = (
        "opinion"
        if plan.product == "opinions"
        else "final"
        if step == plan.following[-1]
        else "contribution"
    )
    awaiting = (
        output == "contribution" and can_publish
        if through_seq is not None
        else run.get("awaiting_publication") == str(assignment_id)
    )
    if state == "running" and awaiting:
        state = "awaiting_publication"
    return RoomPlanProgress.model_validate(
        {"purpose": step.purpose, "output": output, "state": state}
    )


async def company_candidates(
    db: AsyncSession, actor: OrgContext, candidates: list[RoomRosterEntry]
) -> list[RoomRosterEntry]:
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
    refs = [(entry, agent_ref(entry.id, entry.display_name)) for entry in candidates]
    policy = await tool_risk_from_settings(
        db, actor.tenant_id, settings, resource_key=(DELEGATION.key, *(ref.key for _, ref in refs))
    )
    if policy is None:
        return candidates
    if policy.switched_off(DELEGATION):
        return []
    return [entry for entry, ref in refs if not policy.switched_off(ref)]


async def require_plan_policy(
    db: AsyncSession, actor: OrgContext, agent: Agent, *, automatic: bool
) -> None:
    ref = agent_ref(agent.id, agent.name)
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
    company = await tool_risk_from_settings(
        db, actor.tenant_id, settings, resource_key=(DELEGATION.key, ref.key)
    )
    if company and (company.switched_off(DELEGATION) or company.switched_off(ref)):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    if (
        automatic
        and company
        and any(
            company.always_asks(resource) or company.tool_asks(resource)
            for resource in (DELEGATION, ref)
        )
    ):
        raise GateRejected(GateReason.POLICY_BLOCKED)


async def participant_pin(
    db: AsyncSession,
    actor: OrgContext,
    request: RoomRequest,
    agent_id: UUID,
    authz: AuthzService,
    *,
    automatic: bool,
) -> str:
    state = await load_room_work_actor(db, actor, request.room_id, agent_id, authz)
    require_room_writable(state)
    if actor.user_id != request.requester_user_id or state.period.id != request.member_period_id:
        raise room_not_found()
    await require_plan_policy(db, actor, state.agent, automatic=automatic)
    terms = await consent_terms(db, actor, request, state.agent, authz=authz)
    return recovery_digest(actor.tenant_id, "room-plan-consent", terms)


async def start_plan(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room: Room,
    request: RoomRequest,
    task_id: UUID,
    scope: RoomTimelineScope,
    *,
    automatic: bool,
    selected_opinions: tuple[UUID, ...] = (),
) -> None:
    from app.services.room_routing_choices import pending_request
    from app.services.room_timeline_messages import routing_request_text

    fresh = await pending_request(db, actor, authz, room.id, task_id)
    verdict = fresh.routing_verdict or {}
    if selected_opinions:
        if automatic:
            raise stale()
        manual = RoomCollaborationPlan(
            product="opinions",
            parallel=tuple(
                RoomPlanStep(agent_id=agent_id, purpose="opinion") for agent_id in selected_opinions
            ),
            following=(),
        )
        verdict = {
            "kind": "assign",
            "reason": "requester_choice",
            "candidate": str(selected_opinions[0]),
            "visibility": scope.visibility_digest,
            "plan": manual.model_dump(mode="json"),
            "previous_routing": verdict,
        }
    if (
        request.id != fresh.id
        or fresh.plan_state is not None
        or fresh.routing_disposition != "open"
        or room.archived_at
        or not scope.writable
        or "can_request" not in scope.permissions
        or verdict.get("visibility") != scope.visibility_digest
        or not verdict.get("plan")
        or task_id != uuid5(request.id, "unassigned")
        or not verdict.get("direct")
        and not await routing_request_text(db, scope, request.message_id, request.input_version)
    ):
        raise stale()
    plan = RoomCollaborationPlan.model_validate(verdict["plan"])
    eligible = {p.id for p in scope.directory.roster if p.kind == "agent" and p.can_request}
    if not plan.participants <= eligible:
        raise room_not_found()
    if automatic and (
        room.response_mode != "automatic" or set(scope.directory.member_periods) != {actor.user_id}
    ):
        raise stale()
    if await db.scalar(
        select(RoomAssignment.id).where(RoomAssignment.request_id == request.id).limit(1)
    ):
        raise stale()
    await check_assignment_budget(db, request, additional=len(plan.parallel) + len(plan.following))
    pins = {
        str(agent): await participant_pin(db, actor, request, agent, authz, automatic=automatic)
        for agent in sorted(plan.participants)
    }
    request.plan_state = "running"
    request.plan_next_check_at = datetime.now(UTC)
    request.routing_verdict = {
        **verdict,
        "plan_run": {
            "pins": pins,
            "attempts": [],
            "generation": room.work_generation,
            "automatic": automatic,
        },
    }
    for index in range(1, len(plan.parallel)):
        db.add(
            RoomTask(
                id=uuid5(request.id, f"plan-task:{index}"),
                room_id=room.id,
                tenant_id=actor.tenant_id,
                org_id=actor.org_id,
                request_id=request.id,
            )
        )
    await db.flush()


def _direct_contribution(agent: RoomRosterEntry | None) -> RoomPlanStep:
    if agent is None or agent.kind != "agent" or not agent.can_request:
        raise room_not_found()
    if agent.role_label == "writer":
        return RoomPlanStep(agent_id=agent.id, purpose="draft")
    if agent.role_label == "reviewer":
        return RoomPlanStep(agent_id=agent.id, purpose="review")
    return RoomPlanStep(agent_id=agent.id, purpose="investigate")


async def start_direct_synthesis(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room: Room,
    request: RoomRequest,
    task_id: UUID,
    selected: list[UUID],
    final_agent: UUID,
) -> None:
    from app.models.room_work import RoomMessage
    from app.services.room_timeline_scope import timeline_scope

    message = await db.get_one(RoomMessage, request.message_id)
    declared = {UUID(value) for value in message.target_agent_ids}
    if (
        final_agent not in declared
        or len(declared) < 2
        or declared != set(selected)
        or request.room_id != message.room_id
        or request.requester_user_id != actor.user_id
    ):
        raise room_not_found()
    scope = await timeline_scope(db, actor, room_id=room.id, authz=authz)
    plan = RoomCollaborationPlan(
        product="synthesis",
        parallel=tuple(
            _direct_contribution(scope.directory.get("agent", agent_id))
            for agent_id in sorted(declared - {final_agent})
        ),
        following=(RoomPlanStep(agent_id=final_agent, purpose="aggregate"),),
    )
    request.routing_verdict = {
        "kind": "assign",
        "reason": "mention",
        "candidate": str(final_agent),
        "direct": True,
        "plan": plan.model_dump(mode="json"),
        "visibility": scope.visibility_digest,
    }
    await db.flush()
    await start_plan(db, actor, authz, room, request, task_id, scope, automatic=False)
