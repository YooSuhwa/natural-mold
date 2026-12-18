from __future__ import annotations

import uuid
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import (
    agent_identity_requires_fixed,
    agent_not_found,
    invalid_schedule_config,
    invalid_trigger_type,
    schedule_limit_reached,
    schedule_too_frequent,
    trigger_already_running,
    trigger_not_found,
)
from app.models.agent_trigger import AgentTrigger
from app.schemas.trigger import (
    TriggerCreate,
    TriggerPreview,
    TriggerResponse,
    TriggerRunResponse,
    TriggerSummaryResponse,
    TriggerUpdate,
)
from app.services import audit_service, trigger_service
from app.services.trigger_schedule_service import (
    LIMIT_MESSAGE,
    TOO_FREQUENT_MESSAGE,
    get_trigger_run,
    preview_cron,
)

router = APIRouter(tags=["triggers"])
TRIGGERS = PRIVATE("agent_triggers")
TRIGGER = PRIVATE("agent_triggers", param="trigger_id")


def _trigger_metadata(trigger: AgentTrigger) -> dict[str, object]:
    return {
        "agent_id": str(trigger.agent_id),
        "trigger_type": trigger.trigger_type,
        "schedule_config_keys": sorted((trigger.schedule_config or {}).keys()),
        "timezone": trigger.timezone,
        "conversation_policy": trigger.conversation_policy,
        "status": trigger.status,
        "input_message_length": len(trigger.input_message or ""),
        "max_runs": trigger.max_runs,
        "auto_pause_after_failures": trigger.auto_pause_after_failures,
        "approval_policy": trigger.approval_policy,
    }


async def _record_trigger_audit(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    action: str,
    trigger: AgentTrigger,
    outcome: str = "success",
    reason_code: str | None = None,
    reason_message: str | None = None,
    run_id: str | uuid.UUID | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    await audit_service.record_self_event(
        db,
        user,
        action=action,
        target_type="trigger",
        target_id=trigger.id,
        target_name=trigger.name,
        outcome=outcome,
        reason_code=reason_code,
        reason_message=reason_message,
        request=request,
        run_id=run_id,
        metadata={**_trigger_metadata(trigger), **(metadata or {})},
    )


def _map_trigger_validation(exc: ValueError) -> None:
    if "agent not found" in str(exc):
        raise agent_not_found() from exc
    if "identity_mode must be fixed" in str(exc):
        raise agent_identity_requires_fixed() from exc
    if "trigger_type" in str(exc):
        raise invalid_trigger_type() from exc
    if str(exc) == TOO_FREQUENT_MESSAGE:
        raise schedule_too_frequent() from exc
    if str(exc) == LIMIT_MESSAGE:
        raise schedule_limit_reached() from exc
    raise invalid_schedule_config() from exc


@router.get("/api/triggers", response_model=list[TriggerResponse])
@authz_policy(TRIGGERS)
async def list_all_triggers(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    return await trigger_service.list_user_triggers(db, context)


@router.get("/api/triggers/summary", response_model=TriggerSummaryResponse)
@authz_policy(TRIGGERS)
async def trigger_summary(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    return await trigger_service.schedule_summary(db, context)


@router.get("/api/triggers/preview", response_model=TriggerPreview)
@authz_policy(TRIGGERS)
def trigger_preview(
    expression: str | None = Query(None, max_length=256),
    timezone: str = Query("Asia/Seoul", max_length=128),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> TriggerPreview:
    try:
        runs = preview_cron(expression, timezone) if expression is not None else []
    except (ZoneInfoNotFoundError, OverflowError) as exc:
        raise invalid_schedule_config() from exc
    except ValueError as exc:
        _map_trigger_validation(exc)
        raise
    return TriggerPreview(minimum_minutes=settings.trigger_min_interval_minutes, next_runs=runs)


@router.patch("/api/triggers/{trigger_id}", response_model=TriggerResponse)
@authz_policy(TRIGGER)
async def update_trigger_global(
    trigger_id: uuid.UUID,
    data: TriggerUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger:
        raise trigger_not_found()
    await require_agent_run(context, trigger.agent_id, authz=authz)
    try:
        updated = await trigger_service.update_trigger(db, trigger, data, context=context)
    except ValueError as exc:
        _map_trigger_validation(exc)
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.update",
        trigger=updated,
        metadata={
            "changed_fields": sorted(data.model_fields_set - {"input_message"}),
            "input_message_changed": "input_message" in data.model_fields_set,
        },
    )
    await db.commit()
    return updated


@router.delete("/api/triggers/{trigger_id}", status_code=204)
@authz_policy(TRIGGER)
async def delete_trigger_global(
    trigger_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger:
        raise trigger_not_found()
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.delete",
        trigger=trigger,
    )
    await trigger_service.delete_trigger(db, trigger, context)


@router.post("/api/triggers/{trigger_id}/run-now", response_model=TriggerRunResponse)
@authz_policy(TRIGGER)
async def run_trigger_now(
    trigger_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger:
        raise trigger_not_found()
    await require_agent_run(context, trigger.agent_id, authz=authz)

    from datetime import UTC, datetime

    from app.agent_runtime.trigger_calendar import capture, firing_scope
    from app.agent_runtime.trigger_executor import execute_trigger
    from app.conversation_runs import triggers as trigger_jobs

    try:
        with firing_scope(capture(datetime.now(UTC), trigger.schedule_config, manual=True)):
            handled, run = await trigger_jobs.run_now(db, context, trigger_id)
            if not handled:
                await db.commit()
                executed = await execute_trigger(str(trigger_id), force=True)
                run = (
                    await get_trigger_run(db, trigger_id, user.id, executed.id)
                    if executed is not None
                    else None
                )
    except trigger_service.TriggerRunInFlightError:
        raise trigger_already_running() from None
    if run is None:
        raise trigger_not_found()
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.run_now",
        trigger=trigger,
        outcome="success" if run.status == "success" else "failure",
        reason_code=None if run.status == "success" else "trigger_run_failed",
        reason_message=run.error_message,
        run_id=run.id,
        metadata={"run_status": run.status, "source": run.source},
    )
    await db.commit()
    return run


@router.get("/api/triggers/{trigger_id}/runs", response_model=list[TriggerRunResponse])
@authz_policy(TRIGGER)
async def list_trigger_runs(
    trigger_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger:
        raise trigger_not_found()
    return await trigger_service.list_trigger_runs(db, trigger_id, user.id)


@router.get(
    "/api/agents/{agent_id}/triggers",
    response_model=list[TriggerResponse],
)
@authz_policy(TRIGGERS)
async def list_agent_triggers(
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    agent = await trigger_service.get_owned_agent(db, agent_id, context)
    if not agent:
        raise agent_not_found()
    return await trigger_service.list_triggers(db, agent_id, context)


@router.post(
    "/api/agents/{agent_id}/triggers",
    response_model=TriggerResponse,
    status_code=201,
)
@authz_policy(TRIGGERS)
async def create_trigger(
    agent_id: uuid.UUID,
    data: TriggerCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    agent = await trigger_service.get_owned_agent(db, agent_id, context)
    if not agent:
        raise agent_not_found()
    await require_agent_run(context, agent_id, authz=authz)
    try:
        trigger = await trigger_service.create_trigger(db, agent_id, context, data)
    except ValueError as exc:
        _map_trigger_validation(exc)
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.create",
        trigger=trigger,
    )
    await db.commit()
    return trigger


@router.put(
    "/api/agents/{agent_id}/triggers/{trigger_id}",
    response_model=TriggerResponse,
)
@authz_policy(TRIGGER)
async def update_agent_trigger(
    agent_id: uuid.UUID,
    trigger_id: uuid.UUID,
    data: TriggerUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger or trigger.agent_id != agent_id:
        raise trigger_not_found()
    await require_agent_run(context, agent_id, authz=authz)
    try:
        updated = await trigger_service.update_trigger(db, trigger, data, context=context)
    except ValueError as exc:
        _map_trigger_validation(exc)
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.update",
        trigger=updated,
        metadata={
            "changed_fields": sorted(data.model_fields_set - {"input_message"}),
            "input_message_changed": "input_message" in data.model_fields_set,
        },
    )
    await db.commit()
    return updated


@router.delete(
    "/api/agents/{agent_id}/triggers/{trigger_id}",
    status_code=204,
)
@authz_policy(TRIGGER)
async def delete_agent_trigger(
    agent_id: uuid.UUID,
    trigger_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger or trigger.agent_id != agent_id:
        raise trigger_not_found()
    await _record_trigger_audit(
        db,
        user=user,
        request=request,
        action="trigger.delete",
        trigger=trigger,
    )
    await trigger_service.delete_trigger(db, trigger, context)


@router.get("/api/triggers/{trigger_id}/runs/{run_id}", response_model=TriggerRunResponse)
@authz_policy(TRIGGER)
async def read_trigger_run(
    trigger_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    trigger = await trigger_service.get_trigger(db, trigger_id, context)
    if not trigger:
        raise trigger_not_found()
    run = await get_trigger_run(db, trigger_id, user.id, run_id)
    if not run or run.tenant_id != context.tenant_id or run.agent_id != trigger.agent_id:
        raise trigger_not_found()
    return run
