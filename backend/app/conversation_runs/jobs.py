"""A chat worker holds one accepted run until it has ended.

The job carries references only (the run, and the queued input it was claimed from). The
worker rebuilds everything else through the same reauthorizing launch the API uses, so a
run is started exactly as it would have been in the process that accepted it.

The job lease says which worker is responsible for the run; the run's own owner
generation still decides who may call the model, call tools and store. When a worker
dies its lease runs out, another worker claims the job and either starts the run (it
never began), takes it over (it was enrolled for recovery and went stale), or closes it
without replaying a run whose previous work cannot be recovered.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import Row, Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import input_bound_to_run, owned_input_predicate
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.korean_detector import is_legacy_detector_pin, is_previous_detector_pin
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs import site
from app.conversation_runs.room_controls import (
    LEGACY_ROOM_CONTROL_VERSION,
    ROOM_CONTROL_METADATA_KEY,
    verified_control_version,
)
from app.conversation_runs.site import (
    CHAT_JOBS,
    GATED_ROOM_RUN_JOB,
    GATED_RUN_JOB,
    LEGACY_GATED_ROOM_RUN_JOB,
    LEGACY_GATED_RUN_JOB,
    PREVIOUS_GATED_ROOM_RUN_JOB,
    PREVIOUS_GATED_RUN_JOB,
    ROOM_RUN_JOB,
    ROOM_TEXT_CONTROL_JOB,
    ROOM_TEXT_RUN_JOB,
    RUN_JOB,
)
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    restore_admission_policy,
)
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.jobs.registry import JobFailed
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.room_work_execution import RoomAssignmentRun

logger = logging.getLogger(__name__)
_POLL_SECONDS: Final = 1.0
_START_TRIES: Final = 3
_TAKEOVER_SECONDS: Final = 15.0


def _run_binding(context: OrgContext, run_id: uuid.UUID) -> Select:
    run = ConversationRun
    queued = ConversationRunInput
    assignment_run = RoomAssignmentRun
    receipt = AgUiCommandReceipt
    return (
        select(
            run.status,
            run.is_active,
            run.source,
            run.metadata_json["team_worker_version"].as_integer().label("team_version"),
            run.metadata_json["team_reply_resume"].label("team_resume"),
            run.metadata_json["team_question_start"].label("team_start"),
            select(receipt.run_id)
            .where(
                receipt.run_id == run.id,
                receipt.conversation_id == run.conversation_id,
                receipt.tenant_id == run.tenant_id,
                receipt.org_id == run.org_id,
                receipt.user_id == run.user_id,
                receipt.input_id.is_(None),
                receipt.checkpoint_id.is_not(None),
                receipt.delivery_encrypted.is_not(None),
            )
            .exists()
            .label("has_delivery"),
            Conversation.source.label("conversation_source"),
            assignment_run.assignment_id.label("room_assignment_id"),
            assignment_run.input_id.label("room_input_id"),
            run.metadata_json["queue_input_id"].as_string().label("queued_ref"),
            run.metadata_json[ADMISSION_METADATA_KEY].label("run_pin"),
            run.metadata_json.op("->")(ADMISSION_METADATA_KEY).is_not(None).label("has_run_pin"),
            run.metadata_json[ROOM_CONTROL_METADATA_KEY].label("control_pin"),
            run.metadata_json.op("->")(ROOM_CONTROL_METADATA_KEY)
            .is_not(None)
            .label("has_control_pin"),
            func.coalesce(run.heartbeat_at, run.started_at, run.created_at).label("beat"),
            queued.id.label("input_id"),
            queued.status.label("input_status"),
            (run.agent_id == queued.agent_id).label("agent_matches"),
            queued.admission_policy_snapshot,
            queued.admission_policy_version,
            queued.admission_detector_version,
            queued.admission_inspection_status,
        )
        .select_from(run)
        .join(Conversation, Conversation.id == run.conversation_id)
        .outerjoin(
            assignment_run,
            and_(
                assignment_run.run_id == run.id,
                assignment_run.conversation_id == run.conversation_id,
                assignment_run.tenant_id == run.tenant_id,
                assignment_run.org_id == run.org_id,
            ),
        )
        .outerjoin(queued, input_bound_to_run())
        .where(
            run.id == run_id,
            run.user_id == context.user_id,
            run.org_id == context.org_id,
            run.tenant_id == context.tenant_id,
        )
    )


def protected_job_type(detector_version: str | None) -> str:
    """A worker takes a protected run only when its release can restore the pinned detector."""
    if is_legacy_detector_pin(detector_version):
        return LEGACY_GATED_RUN_JOB
    return PREVIOUS_GATED_RUN_JOB if is_previous_detector_pin(detector_version) else GATED_RUN_JOB


def room_job_type(
    detector_version: str | None, *, room_text: bool = False, control_version: object = None
) -> str:
    if control_version is not None:
        version = verified_control_version(control_version, present=True, room_text=room_text)
        if version == LEGACY_ROOM_CONTROL_VERSION:
            return site.LEGACY_ROOM_TEXT_CONTROL_JOB
        return ROOM_TEXT_CONTROL_JOB
    if room_text:
        return ROOM_TEXT_RUN_JOB
    if detector_version is None:
        return ROOM_RUN_JOB
    if is_previous_detector_pin(detector_version):
        return PREVIOUS_GATED_ROOM_RUN_JOB
    return (
        LEGACY_GATED_ROOM_RUN_JOB
        if is_legacy_detector_pin(detector_version)
        else GATED_ROOM_RUN_JOB
    )


def _job_input_matches_room(row: Row[Any], input_id: uuid.UUID | None) -> bool:
    if row.conversation_source != ROOM_SOURCE:
        return row.room_assignment_id is None
    return (
        row.room_assignment_id is not None
        and input_id is not None
        and row.room_input_id == input_id == row.input_id
        and bool(row.agent_matches)
    )


def _bound_job_type(row: Row[Any], tenant_id: uuid.UUID, input_id: uuid.UUID | None) -> str:
    if row.queued_ref is not None and (input_id is None or row.queued_ref != str(input_id)):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if input_id is not None and (
        row.input_id != input_id
        or not row.agent_matches
        or (row.is_active and row.input_status != "claimed")
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy = restore_admission_policy(
        tenant_id,
        version=row.admission_policy_version,
        inspection=row.admission_inspection_status,
        detector=row.admission_detector_version,
        snapshot=row.admission_policy_snapshot,
    )
    run_policy = GatePolicy.from_snapshot(tenant_id, row.run_pin) if row.has_run_pin else None
    version = verified_control_version(row.control_pin, present=row.has_control_pin)
    if row.conversation_source == ROOM_SOURCE:
        if policy is None or policy != run_policy:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return room_job_type(
            row.admission_detector_version,
            room_text=policy.surface == "room_text",
            control_version=version,
        )
    if version is not None or (policy is not None and policy.surface == "room_text"):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if policy is not None and policy.mode == "off":
        policy = None
    if (
        input_id is None
        and row.input_id is None
        and policy is None
        and row.conversation_source in ("ui", "draft")
        and row.source in ("edit", "regenerate", "resume")
        and run_policy is not None
        and run_policy.surface == "web_chat"
        and run_policy.mode != "off"
        and row.has_delivery
    ):
        return protected_job_type(run_policy.detector_version)
    if policy != run_policy or (policy is not None and input_id is None):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return protected_job_type(policy.detector_version) if policy is not None else RUN_JOB


def _worker_type(row: Row[Any], ordinary: str) -> str:
    if row.team_version is None:
        return ordinary
    if (
        row.team_version != 4
        or ordinary in site.ROOM_JOBS
        or (row.team_resume is None) == (row.team_start is None)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return site.TEAM_RUN_JOB


async def enqueue_run(
    db: AsyncSession,
    context: OrgContext,
    *,
    run_id: uuid.UUID,
    input_id: uuid.UUID | None = None,
) -> Job:
    """Hand ``run_id`` to the workers, in the caller's transaction. One job per run.

    The run of a background task waits for its turn among its parent's tasks
    (``app.async_tasks.slots``): its job is stored unclaimable and released from there.
    """
    from app.async_tasks import slots

    binding = (await db.execute(_run_binding(context, run_id))).one()
    if not _job_input_matches_room(binding, input_id) or (
        binding.room_assignment_id
        != (context.assignment_id if isinstance(context, RoomExecutionContext) else None)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if isinstance(context, RoomExecutionContext) and (
        context.access != "execute"
        or (context.run_id is not None and context.run_id != run_id)
        or (context.input_id is not None and context.input_id != input_id)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    job_type = _worker_type(binding, _bound_job_type(binding, context.tenant_id, input_id))
    if (
        isinstance(context, RoomExecutionContext)
        and context.run_id is not None
        and context.control_version != binding.control_pin
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    payload = {"run_id": str(run_id)}
    if input_id is not None:
        payload["input_id"] = str(input_id)
    job = await service.enqueue(
        db,
        context,
        service.EnqueueRequest(
            job_type,
            payload,
            resource_id=str(run_id),
            idempotency_key=str(run_id),
            max_attempts=settings.chat_run_recovery_max_attempts + 1,
            run_after=slots.start_time(db, run_id),
        ),
        actor_id=context.user_id,
    )
    if slots.is_parked(job):
        parent_id = await slots.parent_of_run(db, context, run_id)
        if parent_id is not None:
            await slots.release(db, context, parent_id)
    return job


async def enqueue_stored_run(db: AsyncSession, context: OrgContext, run_id: uuid.UUID) -> Job:
    """Hand a run that was accepted together with its stored input (a direct message)."""
    input_id = await db.scalar(
        select(ConversationRunInput.id).where(
            ConversationRunInput.run_id == run_id,
            owned_input_predicate(context),
        )
    )
    if input_id is None:
        raise RuntimeError("a run without a stored input cannot be handed to a worker")
    return await enqueue_run(db, context, run_id=run_id, input_id=input_id)


async def _state(
    context: JobContext,
    run_id: uuid.UUID,
    input_id: uuid.UUID | None,
) -> tuple[str, bool, datetime, str, bool] | None:
    if context.type not in CHAT_JOBS or context.actor_id is None:
        return None
    owner = OrgContext(user_id=context.actor_id, tenant_id=context.tenant_id, org_id=context.org_id)
    query = _run_binding(owner, run_id).where(
        select(Job.id)
        .where(
            Job.id == context.job_id,
            Job.type == context.type,
            Job.actor_id == context.actor_id,
            Job.tenant_id == context.tenant_id,
            Job.org_id == context.org_id,
            Job.resource_id == str(run_id),
            Job.idempotency_key == str(run_id),
            Job.state == "running",
            Job.attempts == context.attempt,
        )
        .exists(),
    )
    async with context.session() as db:
        row = (await db.execute(query)).one_or_none()
    if row is None or not _job_input_matches_room(row, input_id):
        return None
    try:
        if row.is_active or row.conversation_source == ROOM_SOURCE:
            expected_type = _bound_job_type(row, context.tenant_id, input_id)
        elif row.has_run_pin:
            policy = GatePolicy.from_snapshot(context.tenant_id, row.run_pin)
            expected_type = protected_job_type(policy.detector_version)
        else:
            expected_type = RUN_JOB
        expected_type = _worker_type(row, expected_type)
    except GateRejected:
        return None
    if expected_type != context.type:
        return None
    return (
        row.status,
        bool(row.is_active),
        row.beat,
        row.source,
        row.conversation_source == ROOM_SOURCE,
    )


async def _start(run_id: uuid.UUID, input_id: uuid.UUID | None) -> None:
    if input_id is not None:
        from app.services.conversation_run_queue_launch import launch_claimed_input_here

        await launch_claimed_input_here(input_id, expected_run_id=run_id)
    else:
        from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run_here

        await dispatch_ag_ui_run_here(run_id)


async def _take_over(run_id: uuid.UUID) -> None:
    from app.services.conversation_run_creation_persistence import mark_stale_active_runs
    from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
    from app.services.conversation_run_queue_worker import _session_factory
    from app.services.conversation_run_recovery import recover_stale_chat_runs

    stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        seconds=settings.chat_run_job_lease_seconds
    )
    sessions = _session_factory()
    if await recover_stale_chat_runs(
        session_factory=sessions, stale_before=stale_before, run_id=run_id
    ):
        return
    if await terminalize_orphaned_prepared_runs(
        session_factory=sessions, stale_before=stale_before, run_id=run_id
    ):
        return
    async with sessions() as db:
        await mark_stale_active_runs(
            db,
            stale_before=stale_before,
            worker_instance_id=None,
            include_workerless=False,
            worker_run_id=run_id,
        )
        await db.commit()


async def run_job(context: JobContext) -> dict[str, Any]:
    run_id = uuid.UUID(str(context.payload["run_id"]))
    with site.holding_job_lease(run_id, context.lease_lost):
        return await _hold_run(context, run_id)


async def _hold_run(context: JobContext, run_id: uuid.UUID) -> dict[str, Any]:
    from app.services.conversation_run_worker import get_run_task_registry

    raw_input = context.payload.get("input_id")
    input_id = uuid.UUID(str(raw_input)) if raw_input else None
    tasks = get_run_task_registry()
    clock = asyncio.get_running_loop().time
    starts = 0
    next_takeover = 0.0
    while True:
        if not context.owns_lease(clock()):
            context.lease_lost.set()
            return {"status": "lease_lost"}
        task = tasks.get(run_id)
        if task is not None:
            if site.stopping():
                tasks.request_cancel(run_id, reason="shutdown")
            await asyncio.wait({task}, timeout=_POLL_SECONDS)
            continue
        state = await _state(context, run_id, input_id)
        if not context.owns_lease(clock()):
            context.lease_lost.set()
            return {"status": "lease_lost"}
        if state is None:
            return {"status": "missing"}
        status, active, beat, source, is_room = state
        if not active:
            if source == "resume" and not is_room and context.actor_id is not None:
                from app.approvals.waiters import settle_reclaimed

                await settle_reclaimed(
                    run_id,
                    status,
                    OrgContext(
                        tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.actor_id
                    ),
                )
            return {"status": status}
        if site.stopping():
            raise JobFailed("worker_stopping", "the worker is shutting down", retry=True)
        if status == "queued":
            if starts >= _START_TRIES:
                raise JobFailed("run_not_started", "the run could not be started", retry=True)
            starts += 1
            await _start(run_id, input_id)
            if tasks.get(run_id) is None:
                await asyncio.sleep(_POLL_SECONDS)
            continue
        stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=settings.chat_run_job_lease_seconds
        )
        if beat <= stale_before and clock() >= next_takeover:
            await _take_over(run_id)
            next_takeover = clock() + _TAKEOVER_SECONDS
            continue
        await asyncio.sleep(_POLL_SECONDS)


def register_jobs() -> None:
    for name in CHAT_JOBS:
        if registry.get(name) is None:
            registry.register(
                registry.JobType(
                    name,
                    run_job,
                    lease_seconds=settings.chat_run_job_lease_seconds,
                    max_attempts=settings.chat_run_recovery_max_attempts + 1,
                )
            )
