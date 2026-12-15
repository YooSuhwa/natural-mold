"""Advance a selected Room plan only when its exact predecessors have settled."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.config import settings
from app.database import platform_session, tenant_session
from app.exceptions import AppError, RoomBudgetExceeded
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.room_collaboration import RoomCollaborationPlan
from app.services.room_assignment_status_journal import queue_requester_updates
from app.services.room_collaboration import participant_pin
from app.services.room_result_projection import resolve_public_result_reply
from app.services.room_task_controls import RoomAssign, execute_task_control
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work_command_scope import stale

logger = logging.getLogger(__name__)


async def advance_plan(
    db: AsyncSession, actor: OrgContext, room_id: UUID, request_id: UUID
) -> None:
    authz = current_authz()
    room = await lock_room_command(db, actor, room_id)
    request = await db.get_one(RoomRequest, request_id, populate_existing=True)
    if request.plan_state != "running":
        return
    if (request.room_id, request.tenant_id, request.org_id, request.requester_user_id) != (
        room_id,
        actor.tenant_id,
        actor.org_id,
        actor.user_id,
    ):
        raise stale()
    verdict = request.routing_verdict or {}
    run = verdict["plan_run"]
    scope = await timeline_scope(db, actor, room_id=room_id, authz=authz)
    if (
        request.routing_disposition != "open"
        or room.work_generation != run["generation"]
        or not scope.writable
        or scope.period_id != request.member_period_id
        or "can_request" not in scope.permissions
        or run["automatic"]
        and (
            room.response_mode != "automatic"
            or set(scope.directory.member_periods) != {actor.user_id}
            or settings.rooms_evaluated_routing_profiles.get(actor.tenant_id)
            != verdict.get("profile")
        )
    ):
        raise stale()
    plan = RoomCollaborationPlan.model_validate(verdict["plan"])
    eligible = {
        entry.id for entry in scope.directory.roster if entry.kind == "agent" and entry.can_request
    }
    if not plan.participants <= eligible:
        raise stale()
    steps = (*plan.parallel, *plan.following)
    attempts = [UUID(x) for x in run["attempts"]]
    index = len(attempts)
    if index < len(steps):
        receipt_id = uuid5(request.id, f"plan-step:{index}")
        prior = await db.scalar(
            select(RoomWorkCommand).where(
                RoomWorkCommand.client_request_id == receipt_id,
                RoomWorkCommand.request_id == request.id,
                RoomWorkCommand.room_id == room_id,
                RoomWorkCommand.actor_user_id == actor.user_id,
            )
        )
        if prior:
            if prior.status in {"ready", "held", "stopping"}:
                return
            if (
                prior.status != "applied"
                or not prior.result_assignment_id
                or prior.snapshot.get("plan_step") != index
            ):
                raise stale()
            request.routing_verdict = {
                **verdict,
                "plan_run": {
                    **run,
                    "awaiting_publication": None,
                    "attempts": [*run["attempts"], str(prior.result_assignment_id)],
                },
            }
            return
    if index < len(plan.parallel):
        step = steps[index]
        if await participant_pin(
            db, actor, request, step.agent_id, authz, automatic=run["automatic"]
        ) != run["pins"].get(str(step.agent_id)):
            raise stale()
        task_id = uuid5(request.id, "unassigned" if index == 0 else f"plan-task:{index}")
        command = RoomAssign.model_validate(
            {
                "operation": "room_assign",
                "taskId": task_id,
                "expectedAssignmentId": None,
                "agentId": step.agent_id,
                "clientRequestId": uuid5(request.id, f"plan-step:{index}"),
            }
        )
        receipt = await execute_task_control(
            db, actor, room_id, command, authz=authz, plan_step=index
        )
        if receipt.get("workStatus") != "applied" or not receipt.get("assignmentId"):
            raise stale()
        request.routing_verdict = {
            **(request.routing_verdict or verdict),
            "plan_run": {**run, "attempts": [*run["attempts"], str(receipt["assignmentId"])]},
        }
        return
    active = attempts if len(attempts) == len(plan.parallel) else attempts[-1:]
    parents = list(
        (
            await db.scalars(
                select(RoomAssignment).where(
                    RoomAssignment.id.in_(active),
                    RoomAssignment.room_id == room_id,
                    RoomAssignment.request_id == request.id,
                )
            )
        ).all()
    )
    if len(parents) != len(active) or any(
        not p.is_current or p.status in {"failed", "canceled", "rejected"} for p in parents
    ):
        raise stale()
    if any(p.status != "completed" for p in parents):
        return
    if index == len(steps):
        # The room writer lock orders the last individual completion before the
        # requester-only settlement updates, including for an in-flight stream.
        request.routing_verdict = {
            **verdict,
            "plan_run": {**run, "completed_after_seq": room.journal_seq},
        }
        request.plan_state, request.plan_next_check_at = "completed", None
        await queue_requester_updates(db, actor, room_id, request_id, attempts)
        return
    step = steps[index]
    if await participant_pin(
        db, actor, request, step.agent_id, authz, automatic=run["automatic"]
    ) != run["pins"].get(str(step.agent_id)):
        raise stale()
    materials = []
    by_id = {p.id: p for p in parents}
    for parent_id in active:
        parent = by_id[parent_id]
        result = await db.scalar(
            select(RoomAssignmentResult)
            .join(RoomAssignmentRun, RoomAssignmentRun.run_id == RoomAssignmentResult.run_id)
            .where(
                RoomAssignmentResult.assignment_id == parent.id,
                RoomAssignmentResult.request_id == request.id,
                RoomAssignmentResult.room_id == room_id,
            )
            .order_by(
                RoomAssignmentRun.request_run_number.desc(), RoomAssignmentResult.version.desc()
            )
            .limit(1)
        )
        if result is None:
            return
        if not await resolve_public_result_reply(db, actor, room_id, result.id, authz=authz):
            if run.get("awaiting_publication") != str(parent.id):
                request.routing_verdict = {
                    **verdict,
                    "plan_run": {**run, "awaiting_publication": str(parent.id)},
                }
            return
        materials.append({"resultId": str(result.id), "version": result.version})
    anchor = by_id[active[0]]
    handoff = RoomAssign.model_validate(
        {
            "operation": "room_assign",
            "taskId": anchor.task_id,
            "expectedAssignmentId": anchor.id,
            "clientRequestId": uuid5(request.id, f"plan-step:{index}"),
            "agentId": step.agent_id,
            "handoff": {**materials[0], "materials": materials[1:], "purpose": step.purpose},
        }
    )
    await execute_task_control(db, actor, room_id, handoff, authz=authz, plan_step=index)


async def recover_collaboration_plans(*, limit: int = 32) -> int:
    due = (RoomRequest.plan_state == "running", RoomRequest.plan_next_check_at <= datetime.now(UTC))
    async with platform_session("rooms.plan_recovery") as scan:
        candidates = (
            await scan.execute(
                select(
                    RoomRequest.id,
                    RoomRequest.tenant_id,
                    RoomRequest.org_id,
                    RoomRequest.room_id,
                    RoomRequest.requester_user_id,
                )
                .where(*due)
                .order_by(RoomRequest.plan_next_check_at, RoomRequest.id)
                .limit(limit)
            )
        ).all()
    claimed = 0
    for request_id, tenant_id, org_id, room_id, user_id in candidates:
        actor = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=user_id)
        try:
            async with tenant_session(actor) as db:
                claim = await db.scalar(
                    update(RoomRequest)
                    .where(
                        RoomRequest.id == request_id,
                        RoomRequest.room_id == room_id,
                        RoomRequest.requester_user_id == user_id,
                        *due,
                    )
                    .values(plan_next_check_at=datetime.now(UTC) + timedelta(seconds=5))
                    .returning(RoomRequest.id)
                )
                await db.commit()
                if not claim:
                    continue
                claimed += 1
                try:
                    async with db.begin_nested():
                        await advance_plan(db, actor, room_id, request_id)
                except (AppError, RoomBudgetExceeded) as exc:
                    status = exc.status if isinstance(exc, AppError) else exc.status_code
                    if status not in {403, 404, 409, 422}:
                        raise
                    stopped = await db.scalar(
                        update(RoomRequest)
                        .where(
                            RoomRequest.id == request_id,
                            RoomRequest.room_id == room_id,
                            RoomRequest.requester_user_id == user_id,
                            RoomRequest.plan_state == "running",
                        )
                        .values(plan_state="stopped", plan_next_check_at=None)
                        .returning(RoomRequest.routing_verdict)
                    )
                    if stopped:
                        run = stopped.get("plan_run") or {}
                        attempts = [UUID(value) for value in run.get("attempts", [])]
                        await queue_requester_updates(db, actor, room_id, request_id, attempts)
                await db.commit()
        except Exception as exc:
            logger.warning(
                "Room plan recovery deferred request=%s error=%s", request_id, type(exc).__name__
            )
    return claimed
