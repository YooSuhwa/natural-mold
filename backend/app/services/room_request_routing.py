"""Persist one private recommendation after the untargeted post commits."""

import time
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.room_text import require_room_control_workers
from app.database import async_session, platform_session
from app.exceptions import AppError, RoomBudgetExceeded
from app.models.model import Model
from app.models.room_work import RoomAssignment, RoomRequest
from app.services.room_router_usage import reserve_room_router_call, settle_room_router_call
from app.services.room_routing_choices import pending_request
from app.services.room_routing_model import (
    MAX_CANDIDATES,
    MAX_REQUEST_CHARS,
    ModelResult,
    ask_router,
    routing_profile,
)
from app.services.room_task_controls import RoomAssign, execute_task_control
from app.services.room_timeline_messages import room_work_message_label, routing_request_text
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope
from app.services.system_credential_resolver import (
    SystemModelNotConfiguredError,
    resolve_system_model,
)


def _verdict(
    choice: ModelResult, scope: RoomTimelineScope, *, model: str | None = None, elapsed: int = 0
) -> dict:
    return {
        "kind": choice.kind,
        **({"plan": choice.plan.model_dump(mode="json")} if choice.plan else {}),
        "reason": choice.reason,
        "candidate": str(choice.candidate) if choice.candidate else None,
        "task": str(choice.task) if choice.task else None,
        "model": model,
        "policy": scope.policy_version,
        "visibility": scope.visibility_digest,
        "elapsed_ms": elapsed,
    }


async def _tasks(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, eligible: set[UUID]
) -> dict[UUID, tuple[UUID, str]]:
    rows = await db.execute(
        select(RoomAssignment.task_id, RoomAssignment.agent_id, RoomRequest.message_id)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomAssignment.room_id == scope.room_id,
            RoomRequest.requester_user_id == actor.user_id,
            RoomRequest.member_period_id == scope.period_id,
            RoomAssignment.agent_id.in_(eligible),
            RoomAssignment.is_current.is_(True),
            RoomAssignment.status.in_(("queued", "running", "waiting", "completed")),
        )
        .order_by(RoomAssignment.created_at.desc(), RoomAssignment.id)
        .limit(8)
    )
    result = {}
    for task, agent, message in rows:
        label = await room_work_message_label(db, scope, message)
        if label:
            result[task] = (agent, label[1])
    return result


async def _assign_selected(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    scope: RoomTimelineScope,
    task_id: UUID,
    candidate: UUID,
    *,
    profile: str | None = None,
) -> None:
    # A worker or membership change leaves the committed decision available for confirmation.
    await db.commit()
    await require_room_control_workers()
    room = await lock_room_command(db, actor, scope.room_id)
    fresh = await pending_request(db, actor, authz, scope.room_id, task_id)
    current = await timeline_scope(db, actor, room_id=scope.room_id, authz=authz)
    verdict = fresh.routing_verdict or {}
    if (
        room.response_mode != "automatic"
        or fresh.routing_disposition != "open"
        or current.visibility_digest != scope.visibility_digest
        or current.policy.mode != "off"
        or set(current.directory.member_periods) != {actor.user_id}
        or verdict.get("candidate") != str(candidate)
        or await routing_request_text(db, current, fresh.message_id, fresh.input_version) is None
    ):
        return
    if profile is not None:
        if settings.rooms_evaluated_routing_profiles.get(actor.tenant_id) != profile:
            return
        async with platform_session("system_llm.resolve", maker=async_session) as platform:
            try:
                system = await resolve_system_model(
                    platform, "text_primary", tenant_id=actor.tenant_id
                )
            except SystemModelNotConfiguredError:
                return
        if profile not in (routing_profile(system), routing_profile(system, collaboration=True)):
            return
    if verdict.get("plan") is not None:
        from app.services.room_collaboration import start_plan

        await start_plan(db, actor, authz, room, fresh, task_id, current, automatic=True)
        await db.commit()
        return
    command = RoomAssign.model_validate(
        {
            "operation": "room_assign",
            "clientRequestId": uuid5(fresh.id, "automatic-assignment"),
            "taskId": task_id,
            "expectedAssignmentId": None,
            "agentId": candidate,
        }
    )
    receipt = await execute_task_control(db, actor, scope.room_id, command, authz=authz)
    fresh.routing_verdict = {
        **verdict,
        "kind": "assign",
        "assignment": receipt["assignmentId"],
        "confirmed_agent": str(candidate),
    }
    await db.commit()


async def route_request(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, task_id: UUID
) -> None:
    room = await lock_room_command(db, actor, room_id)
    request = await pending_request(db, actor, authz, room_id, task_id)
    if request.routing_disposition != "open" or request.routing_verdict is not None:
        return
    scope = await timeline_scope(db, actor, room_id=room_id, authz=authz)
    if not scope.writable or await db.scalar(
        select(RoomAssignment.id).where(RoomAssignment.task_id == task_id).limit(1)
    ):
        return
    candidates = [p for p in scope.directory.roster if p.kind == "agent" and p.can_request]
    fallback = ModelResult("clarify", "ambiguous" if candidates else "no_candidate")
    if len(candidates) == 1:
        fallback = ModelResult("suggest", "role_match", candidates[0].id)
    request.routing_verdict = _verdict(fallback, scope)
    if (
        room.response_mode == "automatic"
        and scope.policy.mode == "off"
        and len(candidates) == 1
        and [p.id for p in scope.directory.roster if p.kind == "user"] == [actor.user_id]
    ):
        await _assign_selected(db, actor, authz, scope, task_id, candidates[0].id)
        return
    if (
        room.response_mode not in ("suggest", "automatic")
        or not 1 < len(candidates) <= MAX_CANDIDATES
        or scope.policy.mode != "off"
    ):
        await db.commit()
        return
    text = await routing_request_text(db, scope, request.message_id, request.input_version)
    if not text or len(text) > MAX_REQUEST_CHARS:
        await db.commit()
        return
    tasks = await _tasks(db, actor, scope, {p.id for p in candidates})
    try:
        async with platform_session("system_llm.resolve", maker=async_session) as platform:
            system = await resolve_system_model(platform, "text_primary", tenant_id=actor.tenant_id)
    except SystemModelNotConfiguredError:
        await db.commit()
        return
    catalog = await db.scalar(
        select(Model)
        .where(
            Model.provider == system.provider,
            Model.model_name == system.model_name,
            Model.kind == "chat",
            Model.tenant_id.is_(None) | (Model.tenant_id == actor.tenant_id),
        )
        .order_by(Model.tenant_id.is_(None), Model.id)
        .limit(1)
    )
    if catalog is None:
        await db.commit()
        return
    collaboration = settings.rooms_evaluated_routing_profiles.get(
        actor.tenant_id
    ) == routing_profile(system, collaboration=True)
    if collaboration:
        from app.services.room_collaboration import company_candidates

        candidates = await company_candidates(db, actor, candidates)
        if len(candidates) < 2:
            request.routing_verdict = _verdict(
                ModelResult("clarify", "ambiguous" if candidates else "no_candidate"), scope
            )
            await db.commit()
            return
        tasks = {t: value for t, value in tasks.items() if value[0] in {p.id for p in candidates}}
    request_id = request.id
    call_id = uuid5(request_id, "routing")
    try:
        async with db.begin_nested():
            reserved = await reserve_room_router_call(
                db,
                context=actor,
                room_id=room_id,
                request_id=request_id,
                call_id=call_id,
                model=catalog,
                credential_scope="tenant" if system.tenant_credential else None,
            )
    except (AppError, RoomBudgetExceeded):
        await db.commit()
        return
    # A replay sees the manual fallback even if this process dies during the model call.
    await db.commit()
    if not reserved:
        return
    start = time.monotonic()
    try:
        if collaboration:
            result = await ask_router(system, text, candidates, tasks, collaboration=True)
        else:
            result = await ask_router(system, text, candidates, tasks)
    except Exception:
        # Provider errors can include prompt content. Keep the existing manual choice.
        result = fallback
    elapsed = round((time.monotonic() - start) * 1000)
    await settle_room_router_call(
        db,
        context=actor,
        room_id=room_id,
        request_id=request_id,
        call_id=call_id,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
    )
    await db.commit()
    room = await lock_room_command(db, actor, room_id)
    fresh = await pending_request(db, actor, authz, room_id, task_id)
    current = await timeline_scope(db, actor, room_id=room_id, authz=authz)
    if (
        fresh.routing_disposition == "open"
        and current.writable
        and current.visibility_digest == scope.visibility_digest
        and room.response_mode in ("suggest", "automatic")
        and await routing_request_text(db, current, fresh.message_id, fresh.input_version) == text
        and not await db.scalar(
            select(RoomAssignment.id).where(RoomAssignment.task_id == task_id).limit(1)
        )
    ):
        profile = routing_profile(system, collaboration=collaboration)
        fresh.routing_verdict = {
            **_verdict(result, current, model=system.model_name, elapsed=elapsed),
            "profile": profile,
        }
        if (
            room.response_mode == "automatic"
            and result.kind == "assign"
            and result.candidate
            and set(current.directory.member_periods) == {actor.user_id}
            and settings.rooms_evaluated_routing_profiles.get(actor.tenant_id) == profile
        ):
            await _assign_selected(
                db, actor, authz, current, task_id, result.candidate, profile=profile
            )
            return
    await db.commit()


async def recommend_after_commit(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, task_id: UUID
) -> None:
    try:
        await route_request(db, actor, authz, room_id, task_id)
    except (AppError, RoomBudgetExceeded):
        # The accepted post and manual selection survive a later policy or budget refusal.
        await db.rollback()
    finally:
        if db.in_transaction():
            await db.rollback()
