"""Continuous scheduler leadership and shared-trigger reconciliation."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import assert_never

import anyio
from sqlalchemy import select

from app.config import settings
from app.database import async_session, platform_session
from app.database_errors import CONNECTION_ERRORS
from app.models.agent_trigger import AgentTrigger
from app.scheduler import (
    add_trigger_job,
    agent_avatar_gc_run,
    authz_job_run,
    build_trigger_schedule_fingerprint,
    cleanup_skill_runtime_roots,
    draft_conversation_gc_run,
    evict_expired_brokers,
    expire_chat_archives,
    expire_private_text,
    fire_workflow_schedules,
    get_scheduler,
    get_trigger_job_next_run_at,
    get_trigger_job_schedule_fingerprint,
    health_check_all_active,
    inspect_skill_catalog,
    orphan_attachment_gc_run,
    poll_mcp_servers_health,
    recover_conversation_queue,
    recover_owner_room_memberships,
    recover_room_work,
    refresh_token_gc_run,
    register_agent_avatar_gc_job,
    register_approval_sweep_job,
    register_archive_expiry_job,
    register_authz_jobs,
    register_broker_eviction_job,
    register_catalog_update_job,
    register_conversation_queue_recovery_job,
    register_conversation_run_stale_sweep_job,
    register_credential_expiry_job,
    register_credential_rotation_job,
    register_draft_conversation_gc_job,
    register_goal_sandbox_maintenance_job,
    register_health_check_job,
    register_llm_call_settlement_job,
    register_mcp_health_job,
    register_orphan_attachment_gc_job,
    register_private_expiry_job,
    register_refresh_token_gc_job,
    register_retention_sweep_job,
    register_room_membership_recovery_job,
    register_room_publication_jobs,
    register_room_work_recovery_job,
    register_skill_catalog_job,
    register_skill_draft_gc_job,
    register_skill_runtime_cleanup_job,
    register_workflow_chat_resume_job,
    register_workflow_schedules_job,
    release_scheduler_leader,
    remind_credential_expiry,
    resume_workflow_chats,
    retention_sweep_run,
    rotate_credentials_to_active_key,
    scheduler_leader_is_healthy,
    settle_abandoned_llm_calls,
    skill_draft_gc_run,
    stop_scheduler,
    sweep_approvals,
    sweep_recoverable_chat_runs,
    sweep_stale_conversation_runs,
    try_acquire_scheduler_leader,
    update_model_catalog,
)
from app.scheduler_chat_notifications import (
    drain_due_chat_notifications,
    register_chat_notification_job,
)
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.scheduler_tenant_purge import (
    register_tenant_export_gc_job,
    register_tenant_purge_job,
    tenant_export_gc_run,
    tenant_purge_run,
)
from app.scheduler_tool_connection_waits import (
    check_due_tool_connection_waits,
    register_tool_connection_wait_job,
)

logger = logging.getLogger(__name__)
_FAILED_CHECKS_ALARM = 3


async def run_leader_scheduler_job(job_id: LeaderSchedulerJobId) -> None:
    """Fence and dispatch one persisted leader-owned maintenance job."""

    if not await scheduler_leader_is_healthy():
        logger.warning("Scheduler maintenance job skipped after leadership loss: %s", job_id)
        return
    match job_id:
        case LeaderSchedulerJobId.CREDENTIAL_EXPIRY:
            await remind_credential_expiry()
        case LeaderSchedulerJobId.CREDENTIAL_ROTATION:
            await rotate_credentials_to_active_key()
        case LeaderSchedulerJobId.CATALOG_UPDATE | LeaderSchedulerJobId.CATALOG_BOOTSTRAP:
            await update_model_catalog()
        case LeaderSchedulerJobId.HEALTH_CHECK:
            await health_check_all_active()
        case LeaderSchedulerJobId.REFRESH_TOKEN_GC:
            await refresh_token_gc_run()
        case LeaderSchedulerJobId.DRAFT_CONVERSATION_GC:
            await draft_conversation_gc_run()
        case LeaderSchedulerJobId.SKILL_DRAFT_GC:
            await skill_draft_gc_run()
        case LeaderSchedulerJobId.ORPHAN_ATTACHMENT_GC:
            await orphan_attachment_gc_run()
        case LeaderSchedulerJobId.MCP_HEALTH:
            await poll_mcp_servers_health()
        case LeaderSchedulerJobId.CONVERSATION_QUEUE_RECOVERY:
            await recover_conversation_queue()
        case LeaderSchedulerJobId.CONVERSATION_RUN_STALE_SWEEP:
            await sweep_stale_conversation_runs()
        case LeaderSchedulerJobId.CHAT_RUN_RECOVERY_SWEEP:
            await sweep_recoverable_chat_runs()
        case LeaderSchedulerJobId.GOAL_SANDBOX_MAINTENANCE:
            from app.services.goal_sandbox_maintenance import maintain_goal_sandboxes

            await maintain_goal_sandboxes()
        case LeaderSchedulerJobId.SKILL_CATALOG:
            await inspect_skill_catalog()
        case LeaderSchedulerJobId.LLM_CALL_SETTLEMENT:
            await settle_abandoned_llm_calls()
        case LeaderSchedulerJobId.SKILL_RUNTIME_CLEANUP:
            cleanup_skill_runtime_roots()
        case LeaderSchedulerJobId.BROKER_EVICTION:
            evict_expired_brokers()
        case (
            LeaderSchedulerJobId.AUTHZ_OUTBOX_DRAIN
            | LeaderSchedulerJobId.AUTHZ_RECONCILE
            | LeaderSchedulerJobId.AUTHZ_EXPIRY
            | LeaderSchedulerJobId.AUTHZ_ALERT
            | LeaderSchedulerJobId.AUTHZ_DELEGATION_VALIDATE
        ):
            await authz_job_run(job_id)
        case LeaderSchedulerJobId.ROOM_MEMBERSHIP_RECOVERY:
            await recover_owner_room_memberships()
        case LeaderSchedulerJobId.ROOM_STATUS_PROJECTION:
            from app.services.room_assignment_status_journal import recover_room_statuses

            await recover_room_statuses()
        case LeaderSchedulerJobId.ROOM_PROGRESS_PROJECTION:
            from app.services.room_progress_dispatcher import recover_room_progresses

            await recover_room_progresses()
        case LeaderSchedulerJobId.ROOM_RESULT_PROJECTION:
            from app.services.room_result_recovery import recover_room_results

            await recover_room_results()
        case LeaderSchedulerJobId.ROOM_WORK_RECOVERY:
            await recover_room_work()
        case LeaderSchedulerJobId.APPROVAL_SWEEP:
            await sweep_approvals()
        case LeaderSchedulerJobId.CHAT_NOTIFICATION_DRAIN:
            await drain_due_chat_notifications()
        case LeaderSchedulerJobId.WORKFLOW_CHAT_RESUME:
            await resume_workflow_chats()
        case LeaderSchedulerJobId.WORKFLOW_SCHEDULES:
            await fire_workflow_schedules()
        case LeaderSchedulerJobId.TOOL_CONNECTION_WAIT_CHECK:
            await check_due_tool_connection_waits()
        case LeaderSchedulerJobId.MOLDY_PRIVATE_EXPIRY:
            await expire_private_text()
        case LeaderSchedulerJobId.CHAT_ARCHIVE_EXPIRY:
            await expire_chat_archives()
        case LeaderSchedulerJobId.AUDIT_ARCHIVE:
            from app.services.retention.job import run_audit_archive

            await run_audit_archive(still_leader=scheduler_leader_is_healthy)
        case LeaderSchedulerJobId.RETENTION_SWEEP:
            await retention_sweep_run()
        case LeaderSchedulerJobId.TENANT_PURGE:
            await tenant_purge_run()
        case LeaderSchedulerJobId.TENANT_EXPORT_GC:
            await tenant_export_gc_run()
        case LeaderSchedulerJobId.AGENT_AVATAR_GC:
            await agent_avatar_gc_run()
        case unreachable:
            assert_never(unreachable)


def _job_id(trigger_id: uuid.UUID) -> str:
    return f"trigger_{trigger_id}"


def _is_schedulable(trigger: AgentTrigger, now: datetime) -> bool:
    if trigger.status != "active":
        return False
    if trigger.max_runs is not None and trigger.run_count >= trigger.max_runs:
        return False
    return trigger.end_at is None or trigger.end_at > now


async def reconcile_trigger_jobs() -> int:
    """Make the leader's APScheduler jobs match shared trigger definitions."""

    scheduler = get_scheduler()
    if not scheduler.running:
        return 0
    async with platform_session("scheduler.trigger_reconcile", maker=async_session) as db:
        result = await db.execute(select(AgentTrigger))
        triggers = list(result.scalars().all())
        now = datetime.now(UTC).replace(tzinfo=None)
        schedulable_ids = {
            _job_id(trigger.id) for trigger in triggers if _is_schedulable(trigger, now)
        }
        stale_job_ids = {
            job.id
            for job in await asyncio.to_thread(scheduler.get_jobs)
            if job.id.startswith("trigger_") and job.id not in schedulable_ids
        }
        for job_id in stale_job_ids:
            await asyncio.to_thread(scheduler.remove_job, job_id)

        unscheduled = 0
        for trigger in triggers:
            if _is_schedulable(trigger, now):
                try:
                    schedule_config = {**trigger.schedule_config, "timezone": trigger.timezone}
                    schedule_fingerprint = build_trigger_schedule_fingerprint(
                        trigger.trigger_type,
                        schedule_config,
                    )
                    if (
                        await asyncio.to_thread(get_trigger_job_schedule_fingerprint, trigger.id)
                        == schedule_fingerprint
                    ):
                        trigger.next_run_at = await asyncio.to_thread(
                            get_trigger_job_next_run_at, trigger.id
                        )
                        continue
                    trigger.next_run_at = await asyncio.to_thread(
                        add_trigger_job,
                        trigger.id,
                        trigger.trigger_type,
                        schedule_config,
                    )
                except CONNECTION_ERRORS:
                    raise
                except Exception:
                    logger.exception(
                        "Trigger %s has an unusable schedule; not scheduled", trigger.id
                    )
                    job_id = _job_id(trigger.id)
                    if await asyncio.to_thread(scheduler.get_job, job_id) is not None:
                        await asyncio.to_thread(scheduler.remove_job, job_id)
                    trigger.next_run_at = None
                    unscheduled += 1
                continue
            if trigger.status == "active":
                trigger.status = "completed"
            trigger.next_run_at = None
        await db.commit()
        return len(schedulable_ids) - unscheduled


def _register_leader_jobs() -> None:
    register_credential_expiry_job()
    register_credential_rotation_job()
    register_health_check_job()
    register_catalog_update_job()
    register_mcp_health_job()
    register_broker_eviction_job()
    register_conversation_run_stale_sweep_job()
    register_conversation_queue_recovery_job()
    register_refresh_token_gc_job()
    register_draft_conversation_gc_job()
    register_orphan_attachment_gc_job()
    register_agent_avatar_gc_job()
    register_skill_draft_gc_job()
    cleanup_skill_runtime_roots()
    register_skill_catalog_job()
    register_skill_runtime_cleanup_job()
    register_llm_call_settlement_job()
    register_goal_sandbox_maintenance_job()
    register_authz_jobs()
    register_room_membership_recovery_job()
    register_room_work_recovery_job()
    register_room_publication_jobs()
    register_retention_sweep_job()
    register_archive_expiry_job()
    register_private_expiry_job()
    register_tenant_purge_job()
    register_tenant_export_gc_job()
    register_approval_sweep_job()
    register_chat_notification_job()
    register_workflow_chat_resume_job()
    register_workflow_schedules_job()
    register_tool_connection_wait_job()


async def activate_scheduler() -> None:
    """Start the local scheduler and rebuild every leader-owned job."""

    scheduler = get_scheduler()
    scheduler_was_started = not scheduler.running
    if scheduler_was_started:
        await asyncio.to_thread(scheduler.start, paused=True, event_loop=asyncio.get_running_loop())
    await asyncio.to_thread(_register_leader_jobs)
    trigger_count = await reconcile_trigger_jobs()
    if scheduler_was_started:
        scheduler.resume()
    logger.info("Scheduler leadership activated with %d active trigger(s)", trigger_count)


async def activate_scheduler_with_recovery() -> bool:
    """Activate leadership or release a partially initialised takeover."""

    try:
        await activate_scheduler()
    except CONNECTION_ERRORS:
        await asyncio.to_thread(stop_scheduler)
        await release_scheduler_leader()
        logger.warning("Scheduler activation failed; leadership released for retry", exc_info=True)
        return False
    return True


async def maintain_scheduler_leadership() -> bool:
    """Validate current leadership or atomically take over from a prior leader."""

    if await scheduler_leader_is_healthy():
        if get_scheduler().running:
            try:
                await reconcile_trigger_jobs()
            except CONNECTION_ERRORS:
                logger.warning("Scheduler trigger reconciliation failed; will retry", exc_info=True)
        else:
            return await activate_scheduler_with_recovery()
        return True

    await asyncio.to_thread(stop_scheduler)
    if not await try_acquire_scheduler_leader():
        return False
    return await activate_scheduler_with_recovery()


async def _monitor_scheduler_leadership() -> None:
    """Keep checking leadership for as long as the process serves.

    This task shares the serving lifetime's task group: an error leaving it would end the
    API (and close the checkpointer under requests that are still running). A database
    that cannot be reached proves nothing about leadership, so the local scheduler is
    fenced and the next round tries again.
    """
    interval = max(settings.scheduler_leadership_poll_seconds, 1.0)
    failures = 0
    while True:
        await anyio.sleep(interval)
        try:
            await maintain_scheduler_leadership()
            failures = 0
        except Exception:
            failures += 1
            logger.log(
                logging.ERROR if failures >= _FAILED_CHECKS_ALARM else logging.WARNING,
                "Scheduler leadership check failed %d time(s) in a row; will retry",
                failures,
                exc_info=True,
            )
            await asyncio.to_thread(stop_scheduler)
            try:
                await release_scheduler_leader()
            except Exception:
                logger.warning("Scheduler leader release failed after a failed check")


@asynccontextmanager
async def scheduler_leadership_runtime() -> AsyncGenerator[None, None]:
    """Run continuous leadership checks for the FastAPI serving lifetime."""

    try:
        await maintain_scheduler_leadership()
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(
                _monitor_scheduler_leadership,
                name="scheduler-leadership-monitor",
            )
            try:
                yield
            finally:
                task_group.cancel_scope.cancel()
    finally:
        with anyio.CancelScope(shield=True):
            await asyncio.to_thread(stop_scheduler)
            await release_scheduler_leader()
