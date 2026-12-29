from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

import anyio
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection

from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.database import async_session, engine, platform_session, platform_sessions
from app.database_errors import CONNECTION_ERRORS
from app.scheduler_dispatch import ServingScheduler
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.schemas.conversation_scope import DraftConversationCleanup

logger = logging.getLogger(__name__)

_DATE_MISFIRE_GRACE_SECONDS = 1
_scheduler: ServingScheduler | None = None
_scheduler_guard = Lock()
_scheduler_leader_connection: AsyncConnection | None = None
_scheduler_leader_guard: anyio.Lock | None = None
_SCHEDULER_ADVISORY_LOCK_ID = 0x4D4F4C4459534348
_SCHEDULER_LOCK_CLASS_ID = _SCHEDULER_ADVISORY_LOCK_ID >> 32
_SCHEDULER_LOCK_OBJECT_ID = _SCHEDULER_ADVISORY_LOCK_ID & 0xFFFFFFFF


async def _close_leader_connection(conn: AsyncConnection) -> None:
    """Discard the connection. It is never returned to the pool: a session whose query
    or unlock failed while the socket lived would keep the advisory lock there, and no
    process could become leader until that pooled connection was recycled."""
    try:
        await conn.invalidate()
        await conn.close()
    except CONNECTION_ERRORS:
        logger.warning("Scheduler leader connection close failed", exc_info=True)


def _get_scheduler_leader_guard() -> anyio.Lock:
    global _scheduler_leader_guard
    if _scheduler_leader_guard is None:
        _scheduler_leader_guard = anyio.Lock()
    return _scheduler_leader_guard


async def _try_acquire_scheduler_leader_unlocked() -> bool:
    """Acquire a process-level scheduler leader lock.

    PostgreSQL uses a session advisory lock so only one backend process
    registers APScheduler jobs. Non-Postgres test/dev engines are no-op
    leaders.
    """

    global _scheduler_leader_connection
    if _scheduler_leader_connection is not None:
        return True
    if engine.dialect.name != "postgresql":
        logger.info("Scheduler leader lock skipped for dialect=%s", engine.dialect.name)
        return True

    try:
        conn = await engine.connect()
    except CONNECTION_ERRORS:
        logger.warning("Scheduler leader database connection failed; will retry", exc_info=True)
        return False
    try:
        acquired = bool(
            (
                await conn.execute(
                    text("select pg_try_advisory_lock(:lock_id)"),
                    {"lock_id": _SCHEDULER_ADVISORY_LOCK_ID},
                )
            ).scalar()
        )
        await conn.commit()
    except CONNECTION_ERRORS:
        await _close_leader_connection(conn)
        logger.warning("Scheduler leader lock attempt failed; will retry", exc_info=True)
        return False
    if not acquired:
        await _close_leader_connection(conn)
        logger.warning("Scheduler leader lock not acquired; skipping scheduler jobs")
        return False
    _scheduler_leader_connection = conn
    logger.info("Scheduler leader lock acquired")
    return True


async def try_acquire_scheduler_leader() -> bool:
    """Serialise process-local attempts to acquire scheduler leadership."""

    async with _get_scheduler_leader_guard():
        return await _try_acquire_scheduler_leader_unlocked()


async def _scheduler_leader_is_healthy_unlocked() -> bool:
    """Return whether this process still owns its PostgreSQL advisory lock."""

    global _scheduler_leader_connection
    if engine.dialect.name != "postgresql":
        return True
    conn = _scheduler_leader_connection
    if conn is None:
        return False
    try:
        result = await conn.execute(
            text(
                """
                select exists (
                    select 1
                    from pg_locks
                    where locktype = 'advisory'
                      and pid = pg_backend_pid()
                      and classid::bigint = :class_id
                      and objid::bigint = :object_id
                      and objsubid = 1
                      and granted
                )
                """
            ),
            {
                "class_id": _SCHEDULER_LOCK_CLASS_ID,
                "object_id": _SCHEDULER_LOCK_OBJECT_ID,
            },
        )
        lock_is_held = bool(result.scalar())
        await conn.commit()
    except CONNECTION_ERRORS:
        lock_is_held = False
    if lock_is_held:
        return True
    _scheduler_leader_connection = None
    await _close_leader_connection(conn)
    logger.warning("Scheduler leader lock lost; scheduler will be fenced")
    return False


async def scheduler_leader_is_healthy() -> bool:
    """Serialise health checks against the lock-holding connection."""

    async with _get_scheduler_leader_guard():
        return await _scheduler_leader_is_healthy_unlocked()


async def _release_scheduler_leader_unlocked() -> None:
    """Release the process-level scheduler leader lock if held."""

    global _scheduler_leader_connection
    conn = _scheduler_leader_connection
    _scheduler_leader_connection = None
    if conn is None:
        return
    try:
        if engine.dialect.name == "postgresql":
            await conn.execute(
                text("select pg_advisory_unlock(:lock_id)"),
                {"lock_id": _SCHEDULER_ADVISORY_LOCK_ID},
            )
            await conn.commit()
    except CONNECTION_ERRORS:
        logger.warning("Scheduler leader unlock failed; closing its connection", exc_info=True)
    finally:
        await _close_leader_connection(conn)


async def release_scheduler_leader() -> None:
    """Serialise scheduler leadership release within this process."""

    async with _get_scheduler_leader_guard():
        await _release_scheduler_leader_unlocked()


def get_scheduler() -> ServingScheduler:
    global _scheduler
    with _scheduler_guard:
        if _scheduler is None:
            jobstores: dict[str, Any] = {}
            try:
                url = make_url(settings.database_url_sync)
                if url.drivername == "postgresql":
                    url = url.set(drivername="postgresql+psycopg")
                jobstores["default"] = SQLAlchemyJobStore(url=url)
            except Exception:
                from apscheduler.jobstores.memory import MemoryJobStore

                jobstores["default"] = MemoryJobStore()
            _scheduler = ServingScheduler(jobstores=jobstores)
        return _scheduler


def stop_scheduler() -> None:
    """Stop and discard the process-local scheduler instance."""

    global _scheduler
    with _scheduler_guard:
        scheduler = _scheduler
        _scheduler = None
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)


def _job_id(trigger_id: uuid.UUID) -> str:
    return f"trigger_{trigger_id}"


def _leader_job_runner() -> Callable[[LeaderSchedulerJobId], Awaitable[None]]:
    from app.scheduler_runtime import run_leader_scheduler_job

    return run_leader_scheduler_job


def _naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def get_trigger_job_next_run_at(trigger_id: uuid.UUID) -> datetime | None:
    scheduler = get_scheduler()
    job = scheduler.get_job(_job_id(trigger_id))
    if not job:
        return None
    return _naive_utc(job.next_run_time)


def build_trigger_schedule_fingerprint(
    trigger_type: str,
    schedule_config: dict[str, Any],
) -> str:
    """Return a stable identity for one persisted trigger schedule."""

    return json.dumps(
        {"schedule_config": schedule_config, "trigger_type": trigger_type},
        sort_keys=True,
        separators=(",", ":"),
    )


def get_trigger_job_schedule_fingerprint(trigger_id: uuid.UUID) -> str | None:
    """Read the schedule identity stored with a process-local trigger job."""

    job = get_scheduler().get_job(_job_id(trigger_id))
    if job is None:
        return None
    match job.args:
        case [str() as persisted_trigger_id, str() as fingerprint] if persisted_trigger_id == str(
            trigger_id
        ):
            return fingerprint
        case _:
            return None


async def execute_scheduled_trigger(trigger_id: str, schedule_fingerprint: str) -> None:
    """Fence a scheduled trigger immediately when this process loses leadership."""

    if not await scheduler_leader_is_healthy():
        logger.warning("Scheduled trigger skipped after scheduler leadership loss: %s", trigger_id)
        return
    from app.agent_runtime.trigger_calendar import capture, firing_scope
    from app.agent_runtime.trigger_executor import execute_trigger
    from app.conversation_runs.triggers import hand_firing_to_workers
    from app.scheduler_dispatch import scheduled_instant

    clock = None
    if (instant := scheduled_instant.get()) is not None:
        definition = json.loads(schedule_fingerprint)
        clock = capture(instant, definition["schedule_config"])
    with firing_scope(clock):
        if await hand_firing_to_workers(uuid.UUID(trigger_id), schedule_fingerprint) is None:
            await execute_trigger(trigger_id)


def add_trigger_job(
    trigger_id: uuid.UUID, trigger_type: str, schedule_config: dict[str, Any]
) -> datetime | None:
    """Register a scheduled job for a trigger."""
    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping job registration for %s", trigger_id)
        return None

    job_id = _job_id(trigger_id)
    timezone_name = str(schedule_config.get("timezone") or "Asia/Seoul")
    timezone = ZoneInfo(timezone_name)
    schedule_fingerprint = build_trigger_schedule_fingerprint(trigger_type, schedule_config)
    job = None

    if trigger_type == "interval":
        minutes = schedule_config.get("interval_minutes", 10)
        job = scheduler.add_job(
            execute_scheduled_trigger,
            IntervalTrigger(minutes=minutes, timezone=timezone),
            id=job_id,
            args=[str(trigger_id), schedule_fingerprint],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Scheduled trigger %s: every %d minutes", trigger_id, minutes)

    elif trigger_type == "cron" and "moldy_calendar_v1" in schedule_config:
        from app.services.moldy_calendar import BriefingTimer

        plan = schedule_config["moldy_calendar_v1"]["plan"]
        job = scheduler.add_job(
            execute_scheduled_trigger,
            BriefingTimer(timezone_name, plan["local_time"], plan["recurrence"] == "weekdays"),
            id=job_id,
            args=[str(trigger_id), schedule_fingerprint],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=None,
        )
    elif trigger_type == "cron":
        expr = schedule_config.get("cron_expression", "0 * * * *")
        job = scheduler.add_job(
            execute_scheduled_trigger,
            CronTrigger.from_crontab(expr, timezone=timezone),
            id=job_id,
            args=[str(trigger_id), schedule_fingerprint],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Scheduled trigger %s: cron %s", trigger_id, expr)

    elif trigger_type == "one_time":
        raw_run_at = schedule_config.get("scheduled_at")
        if not raw_run_at:
            logger.warning("Trigger %s has no scheduled_at; not scheduled", trigger_id)
            return None
        run_at = datetime.fromisoformat(str(raw_run_at).replace("Z", "+00:00"))
        if run_at.tzinfo is None:
            run_at = run_at.replace(tzinfo=timezone)
        if run_at < datetime.now(UTC) - timedelta(seconds=_DATE_MISFIRE_GRACE_SECONDS):
            existing = scheduler.get_job(job_id)
            if existing is not None:
                if get_trigger_job_schedule_fingerprint(trigger_id) == schedule_fingerprint:
                    return _naive_utc(existing.next_run_time)
                scheduler.remove_job(job_id)
            return None
        job = scheduler.add_job(
            execute_scheduled_trigger,
            DateTrigger(run_date=run_at, timezone=timezone),
            misfire_grace_time=_DATE_MISFIRE_GRACE_SECONDS,
            id=job_id,
            args=[str(trigger_id), schedule_fingerprint],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Scheduled trigger %s: one-time %s", trigger_id, raw_run_at)

    return _naive_utc(job.next_run_time if job else None)


def remove_trigger_job(trigger_id: uuid.UUID) -> None:
    """Remove a scheduled job for a trigger."""
    scheduler = get_scheduler()
    job_id = _job_id(trigger_id)
    try:
        scheduler.remove_job(job_id)
        logger.info("Removed trigger job %s", trigger_id)
    except Exception:
        logger.debug("Trigger job %s not found in scheduler", trigger_id)


def pause_trigger_job(trigger_id: uuid.UUID) -> None:
    """Pause a scheduled job for a trigger."""
    scheduler = get_scheduler()
    job_id = _job_id(trigger_id)
    try:
        scheduler.pause_job(job_id)
        logger.info("Paused trigger job %s", trigger_id)
    except Exception:
        logger.debug("Trigger job %s not found in scheduler", trigger_id)


def resume_trigger_job(trigger_id: uuid.UUID) -> None:
    """Resume a paused trigger job."""
    scheduler = get_scheduler()
    job_id = _job_id(trigger_id)
    try:
        scheduler.resume_job(job_id)
        logger.info("Resumed trigger job %s", trigger_id)
    except Exception:
        logger.debug("Trigger job %s not found in scheduler", trigger_id)


CREDENTIAL_ROTATION_JOB_ID = "credential_rotation"
_ROTATION_BATCH = 100


async def rotate_credentials_to_active_key() -> int:
    """Re-encrypt every credential whose ``key_id`` differs from the active key.

    본문은 ``app.credentials.rotation``으로 이관 (BE-S9). 이 wrapper는 영속
    jobstore의 ``app.scheduler`` job 레퍼런스를 보존하고, 모듈 전역
    ``async_session`` / ``_ROTATION_BATCH``를 call-time에 읽어 주입한다
    (테스트 patch 표면).
    """

    from app.credentials import rotation as credential_rotation

    return await credential_rotation.rotate_credentials_to_active_key(
        session_factory=platform_sessions("scheduler.credential_rotation", maker=async_session),
        batch_size=_ROTATION_BATCH,
    )


def _register_cron_job(
    *,
    job_id: str,
    cron_expr: str,
    cron_setting_name: str,
    log_label: str,
    log_extra: str = "",
) -> None:
    """Register a recurring cron-triggered job. Idempotent.

    Centralises the four-step shape every cron job repeats: scheduler-
    running guard, crontab parse with logged ``ValueError``, ``add_job``
    with the consistent dedup flags (``coalesce + max_instances=1``),
    and the success log. ``log_extra`` lets callers append job-specific
    detail (e.g. ``" (retention=1d)"``) without duplicating the rest.
    """

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping %s registration", log_label)
        return
    try:
        trigger = CronTrigger.from_crontab(cron_expr)
    except ValueError:
        logger.exception("invalid %s=%r; %s not scheduled", cron_setting_name, cron_expr, log_label)
        return
    scheduler.add_job(
        _leader_job_runner(),
        trigger,
        id=job_id,
        args=[LeaderSchedulerJobId(job_id)],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("Scheduled %s: cron %s%s", log_label, cron_expr, log_extra)


async def remind_credential_expiry() -> None:
    from app.credentials.expiry_notices import remind

    async with platform_session("scheduler.credential_expiry", maker=async_session) as db:
        await remind(db)
        await db.commit()


def register_credential_expiry_job() -> None:
    _register_cron_job(
        job_id=LeaderSchedulerJobId.CREDENTIAL_EXPIRY.value,
        cron_expr="15 0 * * *",
        cron_setting_name="credential_expiry",
        log_label="credential expiry notifications",
    )


def register_credential_rotation_job() -> None:
    _register_cron_job(
        job_id=CREDENTIAL_ROTATION_JOB_ID,
        cron_expr=settings.credential_rotation_cron,
        cron_setting_name="credential_rotation_cron",
        log_label="credential rotation job",
    )


CATALOG_UPDATE_JOB_ID = "catalog_update"
CATALOG_BOOTSTRAP_JOB_ID = "catalog_update_bootstrap"


async def update_model_catalog() -> dict[str, Any]:
    """Run the multi-source catalog refresh + 3-layer merge build."""

    from app.services.model_catalog_updater import update_catalog
    from app.services.model_service import fill_catalog_facts

    try:
        report = await update_catalog()
        async with platform_session("scheduler.model_catalog", maker=async_session) as db:
            await fill_catalog_facts(db)
            await db.commit()
        return report
    except Exception:
        logger.exception("model catalog update failed; will retry next run")
        return {"status": "error"}


def register_catalog_update_job() -> None:
    if settings.app_env == "dev" and settings.e2e_scripted_model_enabled:
        return
    _register_cron_job(
        job_id=CATALOG_UPDATE_JOB_ID,
        cron_expr=settings.catalog_update_cron,
        cron_setting_name="catalog_update_cron",
        log_label="model catalog update",
    )
    _register_catalog_bootstrap_job_if_missing()


def _register_catalog_bootstrap_job_if_missing() -> None:
    """Queue an immediate catalog refresh on fresh clones with no generated catalog."""

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping model catalog bootstrap")
        return

    try:
        from app.services.model_catalog_updater import get_catalog_path
    except Exception:
        logger.exception("could not resolve model catalog path; bootstrap not scheduled")
        return

    catalog_path = get_catalog_path()
    if catalog_path.exists():
        return

    scheduler.add_job(
        _leader_job_runner(),
        DateTrigger(run_date=datetime.now(UTC)),
        id=CATALOG_BOOTSTRAP_JOB_ID,
        args=[LeaderSchedulerJobId.CATALOG_BOOTSTRAP],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("Scheduled model catalog bootstrap because %s is missing", catalog_path)


HEALTH_CHECK_JOB_ID = "health_check_sweep"


async def health_check_all_active() -> dict[str, int]:
    """Probe every active model + MCP server and write history rows.

    Errors during a single probe are swallowed by the service layer so the
    sweep keeps moving — the probe itself records ``unhealthy`` rather than
    aborting the cron run.
    """

    from app.services import health_check as health_check_service

    async with platform_session("scheduler.health_check", maker=async_session) as db:
        counters = await health_check_service.check_all_active(
            db,
            session_factory=platform_sessions("scheduler.health_check", maker=async_session),
        )
        try:
            counters["history_pruned"] = await health_check_service.prune_history(
                db, retention_days=settings.health_check_history_retention_days
            )
        except Exception:
            logger.exception("health check history prune failed; will retry next run")
        return counters


def register_health_check_job() -> None:
    _register_cron_job(
        job_id=HEALTH_CHECK_JOB_ID,
        cron_expr=settings.health_check_cron,
        cron_setting_name="health_check_cron",
        log_label="health check sweep",
    )


REFRESH_TOKEN_GC_JOB_ID = "refresh_token_gc"  # noqa: S105 — scheduler job id, not a secret


async def refresh_token_gc_run() -> int:
    """Delete expired refresh-token rows past the retention window."""

    from app.services.refresh_token_gc import gc_expired_refresh_tokens

    async with platform_session("scheduler.retention_gc", maker=async_session) as db:
        try:
            return await gc_expired_refresh_tokens(
                db, retention_days=settings.refresh_token_gc_retention_days
            )
        except Exception:
            logger.exception("refresh-token GC failed; will retry next run")
            return 0


def register_refresh_token_gc_job() -> None:
    _register_cron_job(
        job_id=REFRESH_TOKEN_GC_JOB_ID,
        cron_expr=settings.refresh_token_gc_cron,
        cron_setting_name="refresh_token_gc_cron",
        log_label="refresh-token GC",
        log_extra=f" (retention={settings.refresh_token_gc_retention_days}d)",
    )


DRAFT_CONVERSATION_GC_JOB_ID = "draft_conversation_gc"


async def draft_conversation_gc_run() -> int:
    """Delete abandoned, message-less ``source="draft"`` conversations.

    Drafts only flip to ``"ui"`` when the user sends a first message; one
    abandoned before sending is invisible to the UI and never cleaned up.
    Removes drafts that are BOTH older than
    ``settings.draft_conversation_gc_retention_hours`` AND have no recorded
    messages. Wrapped so a transient failure doesn't disable the cron.
    """

    from app.services import chat_service

    async with platform_session("scheduler.retention_gc", maker=async_session) as db:
        try:
            return await chat_service.gc_orphan_draft_conversations(
                db,
                DraftConversationCleanup(
                    PlatformScope(), settings.draft_conversation_gc_retention_hours
                ),
            )
        except Exception:
            logger.exception("draft conversation GC failed; will retry next run")
            return 0


def register_draft_conversation_gc_job() -> None:
    _register_cron_job(
        job_id=DRAFT_CONVERSATION_GC_JOB_ID,
        cron_expr=settings.draft_conversation_gc_cron,
        cron_setting_name="draft_conversation_gc_cron",
        log_label="draft conversation GC",
        log_extra=f" (retention={settings.draft_conversation_gc_retention_hours}h)",
    )


SKILL_DRAFT_GC_JOB_ID = "skill_draft_workspace_gc"


async def skill_draft_gc_run() -> int:
    """Sweep ``data/skill-drafts/`` workspaces by session state.

    active/confirming sessions keep their workspace indefinitely; only
    completed/abandoned sessions past the retention window (plus orphan
    dirs without a session row) are removed. Wrapped so a transient
    failure doesn't disable the cron.
    """

    from app.services import skill_draft_workspace

    async with platform_session("scheduler.retention_gc", maker=async_session) as db:
        try:
            return await skill_draft_workspace.gc_stale_draft_workspaces(
                db, retention_hours=settings.skill_draft_gc_retention_hours
            )
        except Exception:
            logger.exception("skill draft workspace GC failed; will retry next run")
            return 0


def register_skill_draft_gc_job() -> None:
    _register_cron_job(
        job_id=SKILL_DRAFT_GC_JOB_ID,
        cron_expr=settings.skill_draft_gc_cron,
        cron_setting_name="skill_draft_gc_cron",
        log_label="skill draft workspace GC",
        log_extra=f" (retention={settings.skill_draft_gc_retention_hours}h)",
    )


async def inspect_skill_catalog() -> int:
    from app.skills.intake import catalog, scanner

    if not scanner.configured():
        return 0
    inspected = 0
    async with platform_session("scheduler.skill_catalog", maker=async_session) as db:
        for _ in range(4):
            if not await scheduler_leader_is_healthy() or not await catalog.inspect_next(
                db, still_leader=scheduler_leader_is_healthy
            ):
                break
            inspected += 1
    return inspected


def register_skill_catalog_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=30),
        next_run_time=datetime.now(UTC),
        id=LeaderSchedulerJobId.SKILL_CATALOG.value,
        args=[LeaderSchedulerJobId.SKILL_CATALOG],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


ORPHAN_ATTACHMENT_GC_JOB_ID = "orphan_attachment_gc"


async def orphan_attachment_gc_run() -> int:
    """Reclaim abandoned chat uploads and expired, unreferenced Room file objects."""

    from app.database import SessionTenant, tenant_session
    from app.services import chat_service
    from app.services.artifacts.proposals import expire_previews
    from app.services.room_file_objects import pending_object_tenants, sweep_unlinked_files

    removed = 0
    async with platform_session("scheduler.retention_gc", maker=async_session) as db:
        try:
            from app.skills.intake.maintenance import backfill, inventory_revisions, sweep_abandoned
            from app.skills.intake.workflow import purge

            await purge(db)
            await sweep_abandoned(db)
            await backfill(db, lambda ctx: tenant_session(ctx, maker=async_session))
            await inventory_revisions(db)
            from app.skills.intake.review import notify_new_reviewers

            await notify_new_reviewers(db)
        except Exception:
            await db.rollback()
            logger.exception("Skill intake GC failed; will retry next run")
        try:
            removed = await chat_service.gc_orphan_attachments(
                db, retention_hours=settings.orphan_attachment_gc_retention_hours
            )
        except Exception:
            await db.rollback()
            logger.exception("orphan attachment GC failed; will retry next run")
        try:
            removed += await expire_previews(db)
        except Exception:
            await db.rollback()
            logger.exception("Document preview GC failed, will retry next run")
        try:
            tenants = await pending_object_tenants(db)
        except Exception:
            logger.exception("Room file GC discovery failed; will retry next run")
            return removed
    for tenant_id in tenants:
        try:
            async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
                removed += await sweep_unlinked_files(db, tenant_id=tenant_id)
        except Exception:
            logger.exception("Room file GC failed for company %s; will retry next run", tenant_id)
    return removed


def register_orphan_attachment_gc_job() -> None:
    _register_cron_job(
        job_id=ORPHAN_ATTACHMENT_GC_JOB_ID,
        cron_expr=settings.orphan_attachment_gc_cron,
        cron_setting_name="orphan_attachment_gc_cron",
        log_label="orphan attachment GC",
        log_extra=f" (retention={settings.orphan_attachment_gc_retention_hours}h)",
    )


async def agent_avatar_gc_run() -> int:
    from app.services.agent_avatar_gc import run_agent_avatar_gc

    try:
        return await run_agent_avatar_gc()
    except Exception:
        logger.exception("agent avatar GC failed; will retry next run")
        return 0


def register_agent_avatar_gc_job() -> None:
    _register_cron_job(
        job_id=LeaderSchedulerJobId.AGENT_AVATAR_GC,
        cron_expr=settings.agent_avatar_gc_cron,
        cron_setting_name="agent_avatar_gc_cron",
        log_label="agent avatar GC",
    )


MCP_HEALTH_JOB_ID = "mcp_health_poll"


async def poll_mcp_servers_health() -> dict[str, int]:
    """Run a quick connectivity probe against every enabled MCP server.

    Distinct from ``health_check_all_active`` (which writes a persistent
    history row): this job only refreshes the lightweight
    ``health_status`` / ``health_polled_at`` / ``health_message`` columns
    so the list view can show a fresh dot without paying for a full sweep.
    본문은 ``app.services.mcp_service``로 이관 (BE-S9).
    """

    from app.database import SessionTenant, tenant_sessions
    from app.services.mcp_health_poll import poll_mcp_health_by_company

    return await poll_mcp_health_by_company(
        platform=platform_sessions("scheduler.mcp_health", maker=async_session),
        company_sessions=lambda tenant: tenant_sessions(SessionTenant(tenant), maker=async_session),
    )


def register_mcp_health_job() -> None:
    """Refresh MCP definitions daily at 04:00 unless an explicit interval is configured."""
    if settings.mcp_health_check_interval_minutes is None:
        _register_cron_job(
            job_id=MCP_HEALTH_JOB_ID,
            cron_expr="0 4 * * *",
            cron_setting_name="MCP_HEALTH_JOB_ID",
            log_label="mcp health poll",
        )
        return

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping mcp health job registration")
        return
    minutes = max(settings.mcp_health_check_interval_minutes, 1)
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(minutes=minutes),
        id=MCP_HEALTH_JOB_ID,
        args=[LeaderSchedulerJobId.MCP_HEALTH],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("Scheduled mcp health poll: every %d minutes", minutes)


BROKER_EVICTION_JOB_ID = "broker_eviction"
_BROKER_EVICTION_INTERVAL_SECONDS = 60
_BROKER_EVICTION_TTL_SECONDS = 300

CONVERSATION_RUN_STALE_SWEEP_JOB_ID = "conversation_run_stale_sweep"
CHAT_RUN_RECOVERY_SWEEP_JOB_ID = "chat_run_recovery_sweep"
APPROVAL_SWEEP_JOB_ID = "approval_sweep"


async def sweep_approvals() -> None:
    """Approval inbox (순번 13): expiring notices, then expired requests end as rejected."""
    from app.approvals.inbox import sweep
    from app.services.independent_job_notifications import recover_independent_job_approvals

    try:
        await sweep()
    finally:
        await recover_independent_job_approvals()


def register_approval_sweep_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=60),
        id=APPROVAL_SWEEP_JOB_ID,
        args=[LeaderSchedulerJobId.APPROVAL_SWEEP],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


WORKFLOW_CHAT_RESUME_JOB_ID = "workflow_chat_resume"


async def resume_workflow_chats() -> None:
    """Workflow tools (workflow-tool-plan 3.2): resume chats whose workflow run has ended."""
    from app.workflows.chat_resume import resume_finished_chats

    await resume_finished_chats()


def register_workflow_chat_resume_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=5),
        id=WORKFLOW_CHAT_RESUME_JOB_ID,
        args=[LeaderSchedulerJobId.WORKFLOW_CHAT_RESUME],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


WORKFLOW_SCHEDULES_JOB_ID = "workflow_schedules"


async def fire_workflow_schedules() -> None:
    """Workflow schedules (workflow-starts-sharing-plan 3.1): start every due one once."""
    from app.workflows.starts import fire_due

    await fire_due()


def register_workflow_schedules_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=30),
        id=WORKFLOW_SCHEDULES_JOB_ID,
        args=[LeaderSchedulerJobId.WORKFLOW_SCHEDULES],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


CONVERSATION_QUEUE_RECOVERY_JOB_ID = "conversation_queue_recovery"


async def recover_conversation_queue() -> None:
    from app.services.conversation_run_queue_worker import recover_conversation_queue as recover

    await recover()


async def recover_room_work() -> None:
    from app.services.room_automation_scheduler import recover_room_schedules
    from app.services.room_collaboration_recovery import recover_collaboration_plans
    from app.services.room_peer_recovery import recover_parked_peer_children
    from app.services.room_work_command_recovery import recover_room_commands
    from app.services.room_work_lifecycle import recover_room_assignment_lifecycle
    from app.services.room_work_recovery import recover_waiting_room_assignments

    for name, sweep in (
        ("assignment lifecycle", recover_room_assignment_lifecycle),
        ("commands", recover_room_commands),
        ("peer children", recover_parked_peer_children),
        ("collaboration plans", recover_collaboration_plans),
        ("room schedules", recover_room_schedules),
        ("waiting assignments", recover_waiting_room_assignments),
    ):
        try:
            await sweep()
        except Exception as error:
            logger.error("Room %s sweep failed: %s", name, type(error).__name__)


def register_room_publication_jobs() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    for job_id in (
        LeaderSchedulerJobId.ROOM_STATUS_PROJECTION,
        LeaderSchedulerJobId.ROOM_RESULT_PROJECTION,
        LeaderSchedulerJobId.ROOM_PROGRESS_PROJECTION,
    ):
        scheduler.add_job(
            _leader_job_runner(),
            IntervalTrigger(seconds=1),
            id=job_id,
            args=[job_id],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )


def register_room_work_recovery_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    job_id = LeaderSchedulerJobId.ROOM_WORK_RECOVERY
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=5),
        id=job_id,
        args=[job_id],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


def register_conversation_queue_recovery_job() -> None:
    scheduler = get_scheduler()
    if not scheduler.running:
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=5),
        id=CONVERSATION_QUEUE_RECOVERY_JOB_ID,
        args=[LeaderSchedulerJobId.CONVERSATION_QUEUE_RECOVERY],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


async def sweep_stale_conversation_runs() -> None:
    """Mark active conversation runs stale after their heartbeat threshold.

    본문은 ``app.services.conversation_run_service``로 이관 (BE-S9).
    """
    from app.services import conversation_run_service
    from app.team.expiry import expire_due, wake_replies

    await conversation_run_service.sweep_stale_conversation_runs(
        session_factory=platform_sessions("scheduler.run_sweep", maker=async_session)
    )
    from app.database import tenant_session

    await wake_replies(
        platform_sessions("scheduler.run_sweep", maker=async_session),
        lambda ctx: tenant_session(ctx, maker=async_session),
    )
    await expire_due(
        platform_sessions("scheduler.run_sweep", maker=async_session),
        lambda ctx: tenant_session(ctx, maker=async_session),
    )


async def sweep_recoverable_chat_runs() -> None:
    """Take over enrolled chats whose API process stopped beating (short threshold)."""
    from app.services.conversation_run_recovery import (
        sweep_recoverable_chat_runs as sweep,
    )

    await sweep(session_factory=platform_sessions("scheduler.run_sweep", maker=async_session))


def evict_expired_brokers() -> None:
    """Drop closed brokers past TTL + force-close stale live brokers.

    Wraps ``event_broker.registry.evict_expired`` so APScheduler can target a
    module-level callable (lambda 는 SQLAlchemyJobStore 직렬화 불가).
    """
    from app.agent_runtime.event_broker import registry as broker_registry

    try:
        evicted = broker_registry.evict_expired(ttl_seconds=_BROKER_EVICTION_TTL_SECONDS)
        if evicted:
            logger.info("EventBroker GC evicted %d closed brokers", evicted)
    except Exception:
        logger.exception("EventBroker eviction failed; will retry next run")


def register_conversation_run_stale_sweep_job() -> None:
    """Register recurring stale conversation run sweep. Idempotent."""

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug(
            "Scheduler not running; skipping conversation run stale sweep job registration"
        )
        return
    seconds = max(int(settings.chat_run_stale_sweep_interval_seconds or 60), 1)
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=seconds),
        id=CONVERSATION_RUN_STALE_SWEEP_JOB_ID,
        args=[LeaderSchedulerJobId.CONVERSATION_RUN_STALE_SWEEP],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("Scheduled conversation run stale sweep: every %ds", seconds)
    if not settings.chat_run_recovery_enabled:
        if scheduler.get_job(CHAT_RUN_RECOVERY_SWEEP_JOB_ID) is not None:
            scheduler.remove_job(CHAT_RUN_RECOVERY_SWEEP_JOB_ID)
        return
    recovery_seconds = max(int(settings.chat_run_recovery_sweep_interval_seconds), 1)
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=recovery_seconds),
        id=CHAT_RUN_RECOVERY_SWEEP_JOB_ID,
        args=[LeaderSchedulerJobId.CHAT_RUN_RECOVERY_SWEEP],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info("Scheduled chat run recovery sweep: every %ds", recovery_seconds)


SKILL_RUNTIME_CLEANUP_JOB_ID = "skill_runtime_cleanup"
_SKILL_RUNTIME_CLEANUP_INTERVAL_SECONDS = 600
_SKILL_RUNTIME_RETENTION_SECONDS = 3600


def cleanup_skill_runtime_roots() -> None:
    """Drop stale ``data/runtime/<thread_id>/`` directories.

    Wraps ``app.marketplace.skill_runtime.cleanup_skill_runtime_roots`` so
    APScheduler can target a module-level callable. 본문(keep-cron-alive
    try/except 포함)은 그쪽으로 이관 (BE-S9).
    """

    from app.marketplace import skill_runtime

    skill_runtime.cleanup_skill_runtime_roots(
        retention_seconds=_SKILL_RUNTIME_RETENTION_SECONDS,
    )


def register_goal_sandbox_maintenance_job() -> None:
    """Keep draining old workspaces when new persistent runs have been disabled."""
    scheduler = get_scheduler()
    if scheduler.running:
        scheduler.add_job(
            _leader_job_runner(),
            IntervalTrigger(seconds=30),
            id=LeaderSchedulerJobId.GOAL_SANDBOX_MAINTENANCE.value,
            args=[LeaderSchedulerJobId.GOAL_SANDBOX_MAINTENANCE],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )


def register_skill_runtime_cleanup_job() -> None:
    """Register the recurring per-thread runtime root cleanup. Idempotent.

    Default cadence: every 10 minutes, retention 1 hour. Conservative
    so an idle conversation cooling between turns doesn't lose its
    runtime root mid-session. LangGraph ``thread_id`` lines up with
    the directory name so future versions can cross-reference the
    checkpointer when picking deletion candidates.
    """

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping skill runtime cleanup registration")
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=_SKILL_RUNTIME_CLEANUP_INTERVAL_SECONDS),
        id=SKILL_RUNTIME_CLEANUP_JOB_ID,
        args=[LeaderSchedulerJobId.SKILL_RUNTIME_CLEANUP],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info(
        "Scheduled skill runtime root cleanup: every %ds (retention=%ds)",
        _SKILL_RUNTIME_CLEANUP_INTERVAL_SECONDS,
        _SKILL_RUNTIME_RETENTION_SECONDS,
    )


LLM_CALL_SETTLEMENT_JOB_ID = "llm_call_settlement"
_LLM_CALL_SETTLEMENT_INTERVAL_SECONDS = 60


async def settle_abandoned_llm_calls() -> None:
    """Give back what model calls of a process that died still hold against a limit."""
    from app.llm_gateway.ledger import PostgresLedger

    try:
        settled = await PostgresLedger().reap()
        if settled:
            logger.info("Settled %d abandoned model calls", settled)
    except Exception:
        logger.exception("Abandoned model calls were not settled; will retry next run")


def register_llm_call_settlement_job() -> None:
    """Register the settlement of abandoned model calls. Idempotent."""
    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping model call settlement registration")
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=_LLM_CALL_SETTLEMENT_INTERVAL_SECONDS),
        id=LLM_CALL_SETTLEMENT_JOB_ID,
        args=[LeaderSchedulerJobId.LLM_CALL_SETTLEMENT],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


def register_broker_eviction_job() -> None:
    """Register the recurring EventBroker GC job (W3-out M4). Idempotent.

    60s interval. ``evict_expired`` 가 (a) closed broker 중 TTL 경과한 것
    (b) 30분 초과 live broker 강제 close 두 단계를 수행한다 — 정상적인
    finally 블록 미수행으로 누락된 broker 가 메모리에 누적되는 것을 막는다.
    """

    scheduler = get_scheduler()
    if not scheduler.running:
        logger.debug("Scheduler not running; skipping broker eviction registration")
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=_BROKER_EVICTION_INTERVAL_SECONDS),
        id=BROKER_EVICTION_JOB_ID,
        args=[LeaderSchedulerJobId.BROKER_EVICTION],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    logger.info(
        "Scheduled EventBroker eviction: every %ds (TTL=%ds)",
        _BROKER_EVICTION_INTERVAL_SECONDS,
        _BROKER_EVICTION_TTL_SECONDS,
    )


async def authz_job_run(job_id: LeaderSchedulerJobId) -> None:
    """Outbox drain / reconcile / expiry cleanup / backlog alert; no-op in legacy mode."""

    from app.authz import jobs

    await jobs.run_job(job_id, settings)


def register_authz_jobs() -> None:
    """Register the authz leader jobs; drop persisted ones the mode no longer schedules."""

    from app.authz import jobs

    scheduler = get_scheduler()
    if not scheduler.running:
        return
    planned = jobs.schedule(settings)
    for job_id in set(jobs.JOBS) - {job_id for job_id, _ in planned}:
        if scheduler.get_job(job_id) is not None:
            scheduler.remove_job(job_id)
    for job_id, trigger in planned:
        scheduler.add_job(
            _leader_job_runner(),
            trigger,
            id=job_id,
            args=[job_id],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    logger.info("Scheduled authz jobs: %s", ", ".join(job_id for job_id, _ in planned) or "none")


async def recover_owner_room_memberships() -> None:
    from app.authz.room_access import rooms_multiplayer
    from app.authz.room_membership_drain import drain_room_memberships
    from app.authz.runtime import runtime_authz

    authz = runtime_authz()
    if not rooms_multiplayer(authz):
        await drain_room_memberships(platform_sessions("rooms.membership_recovery"), authz)


def register_room_membership_recovery_job() -> None:
    """Recover pending local owner periods while shared room authorization is disabled."""
    from app.authz.room_access import rooms_multiplayer
    from app.authz.runtime import runtime_authz

    scheduler = get_scheduler()
    if not scheduler.running:
        return
    job_id = LeaderSchedulerJobId.ROOM_MEMBERSHIP_RECOVERY
    if rooms_multiplayer(runtime_authz()):
        if scheduler.get_job(job_id) is not None:
            scheduler.remove_job(job_id)
        return
    scheduler.add_job(
        _leader_job_runner(),
        IntervalTrigger(seconds=5),
        id=job_id,
        args=[job_id],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )


async def retention_sweep_run() -> None:
    """Daily per-company retention; only scheduled with ``retention_sweep_enabled``."""

    from app.services.retention import job

    if not settings.retention_sweep_enabled:
        return
    try:
        await job.run_retention_sweep(still_leader=scheduler_leader_is_healthy)
    except Exception:
        logger.exception("retention sweep failed; will retry next run")


async def expire_private_text() -> None:
    from app.authz.moldy_private import purge_closed_tabs

    try:
        async with platform_session("scheduler.retention_gc", maker=async_session) as db:
            count = await purge_closed_tabs(db, datetime.now(UTC))
    except Exception:
        logger.error("Temporary chat cleanup failed")
        raise
    if count:
        logger.info("Removed %d closed temporary chat sessions", count)


def register_private_expiry_job() -> None:
    _register_cron_job(
        job_id=LeaderSchedulerJobId.MOLDY_PRIVATE_EXPIRY,
        cron_expr="*/15 * * * *",
        cron_setting_name="private_expiry",
        log_label="temporary chat expiry",
    )


async def expire_chat_archives() -> None:
    from app.agent_runtime.history_archive_retention import purge_expired_archive_chunks
    from app.agent_runtime.runtime_config import runtime_data_dir

    count = await asyncio.to_thread(
        purge_expired_archive_chunks, runtime_data_dir(), int(datetime.now(UTC).timestamp())
    )
    if count:
        logger.info("Removed %d expired chat archive chunks", count)
    if not settings.retention_sweep_enabled:
        from app.services.retention.sweep import purge_tool_windows

        async with platform_session("scheduler.retention_gc", maker=async_session) as db:
            await purge_tool_windows(db, datetime.now(UTC))


def register_archive_expiry_job() -> None:
    _register_cron_job(
        job_id=LeaderSchedulerJobId.CHAT_ARCHIVE_EXPIRY,
        cron_expr=settings.retention_sweep_cron,
        cron_setting_name="retention_sweep_cron",
        log_label="chat archive expiry",
    )


def register_retention_sweep_job() -> None:
    scheduler = get_scheduler()
    sweep = LeaderSchedulerJobId.RETENTION_SWEEP
    archive = LeaderSchedulerJobId.AUDIT_ARCHIVE
    job_id, obsolete = (sweep, archive) if settings.retention_sweep_enabled else (archive, sweep)
    if scheduler.running and scheduler.get_job(obsolete) is not None:
        scheduler.remove_job(obsolete)
    _register_cron_job(
        job_id=job_id,
        cron_expr=settings.retention_sweep_cron,
        cron_setting_name="retention_sweep_cron",
        log_label=job_id.value,
    )
