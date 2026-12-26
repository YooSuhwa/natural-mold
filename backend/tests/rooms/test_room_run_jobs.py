"""Room work moves between processes only with its own capability and exact stored input."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, lock_run_fence
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import (
    LEGACY_LOCAL_DETECTOR_VERSION,
    LOCAL_DETECTOR_VERSION,
    PREVIOUS_LOCAL_DETECTOR_VERSION,
    GatePolicy,
    read_admission_policy,
)
from app.conversation_runs import jobs, site
from app.conversation_runs.jobs import enqueue_run
from app.database import platform_sessions, tenant_sessions
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs import service
from app.jobs.context import JobContext
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRunToolReceipt, utc_now_naive
from app.models.job import Job, JobWorker
from app.models.organization import Tenant
from app.models.room_work_execution import RoomAssignmentRun
from app.services.conversation_run_queue_launch import launch_claimed_input_here
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _pin_input(db: AsyncSession, rows: ExecutionRows) -> None:
    policy = await read_admission_policy(db, rows.actor.tenant_id)
    assert policy.mode == "off"
    rows.run.status = "queued"
    rows.run.metadata_json = {
        "queue_input_id": str(rows.input.id),
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
    }
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_policy_version = policy.version
    rows.input.admission_inspection_status = "not_required"
    await db.flush()


async def _pin_room_text(
    db: AsyncSession, rows: ExecutionRows, mode: Literal["off", "observe", "enforce"]
) -> None:
    await _pin_input(db, rows)
    policy = replace(
        await read_admission_policy(db, rows.actor.tenant_id), mode=mode, surface="room_text"
    )
    rows.run.metadata_json = {
        **(rows.run.metadata_json or {}),
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
    }
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_policy_version = policy.version
    if mode != "off":
        rows.input.admission_inspection_status = "complete"
        rows.input.admission_detector_version = policy.detector_version
    await db.flush()


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
@pytest.mark.parametrize(
    ("control", "expected"),
    [
        (None, site.ROOM_TEXT_RUN_JOB),
        (5, site.LEGACY_ROOM_TEXT_CONTROL_JOB),
        (6, site.ROOM_TEXT_CONTROL_JOB),
    ],
    ids=["v4", "v5", "v6"],
)
async def test_room_product_job_requires_the_pinned_worker_in_all_modes(
    db: AsyncSession, mode: Literal["off", "observe", "enforce"], control: int | None, expected: str
) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_room_text(db, rows, mode)
    if control is not None:
        rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": control}
        await db.flush()
    authz = AuthzService(FakeAuthz(), mode="legacy")
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    assert context.control_version == control
    job = await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert job.type == expected and expected in site.CHAT_JOBS
    await db.commit()
    incompatible = tuple(item for item in site.CHAT_JOBS if item != expected)
    assert not await service.claim(db, worker_id="incompatible", types=incompatible, lease={})
    claimed = await service.claim(db, worker_id="compatible", types=(expected,), lease={})
    assert claimed is not None and claimed.job_id == job.id
    rows.run.status = "completed"
    rows.run.is_active = False
    await db.commit()

    worker = JobContext(
        job_id=claimed.job_id,
        tenant_id=claimed.tenant_id,
        org_id=claimed.org_id,
        actor_id=claimed.actor_id,
        type=claimed.type,
        attempt=claimed.attempt,
        payload=job.payload,
        session=tenant_sessions(rows.actor, maker=TestSession),
        _progress=AsyncMock(),
    )
    assert await jobs.run_job(worker) == {"status": "completed"}

    changed = dict(rows.run.metadata_json or {})
    if control:
        del changed["room_control_version"]
    else:
        changed["room_control_version"] = 5
    rows.run.metadata_json = changed
    await db.commit()
    assert await jobs.run_job(worker) == {"status": "missing"}
    with pytest.raises(GateRejected) as stale_context:
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert stale_context.value.reason == GateReason.INVALID_ADMISSION
    assert list(await db.scalars(select(Job.id))) == [job.id]


@pytest.mark.parametrize("marker", [None, 4, 7, "5", True, 5.0, {}, []])
async def test_invalid_room_control_version_cannot_fall_back_to_v4(
    db: AsyncSession, marker: object
) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_room_text(db, rows, "off")
    authz = AuthzService(FakeAuthz(), mode="legacy")
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": marker}
    with pytest.raises(GateRejected) as refused:
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert refused.value.reason == GateReason.INVALID_ADMISSION
    assert await db.scalar(select(func.count(Job.id))) == 0
    with pytest.raises(GateRejected) as malformed_context:
        await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    assert malformed_context.value.reason == GateReason.INVALID_ADMISSION


async def test_control_version_requires_a_room_text_admission(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    authz = AuthzService(FakeAuthz(), mode="legacy")
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_control_version": 5}
    await db.flush()
    with pytest.raises(GateRejected) as refused:
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert refused.value.reason == GateReason.INVALID_ADMISSION
    assert await db.scalar(select(func.count(Job.id))) == 0
    with pytest.raises(GateRejected) as mismatched_surface:
        await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    assert mismatched_surface.value.reason == GateReason.INVALID_ADMISSION


async def test_control_admission_checks_every_live_chat_worker_without_breaking_v4(
    db: AsyncSession,
) -> None:
    platform = platform_sessions("conversation_run.queue", maker=TestSession)
    await Worker(worker_id="general", maker=TestSession)._beat_worker()
    await Worker(worker_id="v6", maker=TestSession, types=site.CHAT_JOBS)._beat_worker()
    await site.require_room_control_capable_workers(platform)

    v5_types = tuple(item for item in site.CHAT_JOBS if item != site.ROOM_TEXT_CONTROL_JOB)
    await Worker(worker_id="v5", maker=TestSession, types=v5_types)._beat_worker()
    await site.require_room_text_capable_workers(platform)
    with pytest.raises(GateRejected) as refused:
        await site.require_room_control_capable_workers(platform)
    assert refused.value.reason == GateReason.WORKER_INCOMPATIBLE
    assert refused.value.status == 503

    old = await db.get_one(JobWorker, "v5")
    old.heartbeat_at = service.now() - timedelta(minutes=2)
    await db.commit()
    await site.require_room_control_capable_workers(platform)


async def test_room_worker_job_can_only_be_issued_for_the_exact_checked_pair(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    authz = AuthzService(FakeAuthz(), mode="legacy")
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)

    with pytest.raises(GateRejected):
        await enqueue_run(db, rows.actor, run_id=rows.run.id, input_id=rows.input.id)
    with pytest.raises(GateRejected):
        await enqueue_run(db, context, run_id=rows.run.id)
    with pytest.raises(GateRejected):
        await enqueue_run(db, context, run_id=rows.run.id, input_id=uuid4())
    saved = rows.run.metadata_json
    rows.run.metadata_json = {
        **(saved or {}),
        ADMISSION_METADATA_KEY: GatePolicy(
            tenant_id=context.tenant_id, mode="off", action="block"
        ).to_snapshot(),
    }
    with pytest.raises(GateRejected):
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert await db.scalar(select(func.count(Job.id))) == 0

    rows.run.metadata_json = saved
    correct = await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    assert (correct.type, correct.payload) == (
        site.ROOM_RUN_JOB,
        {"run_id": str(rows.run.id), "input_id": str(rows.input.id)},
    )
    assert (
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    ).id == correct.id
    await db.execute(delete(RoomAssignmentRun).where(RoomAssignmentRun.run_id == rows.run.id))
    with pytest.raises(GateRejected):
        await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)


async def test_known_run_id_cannot_launch_another_persisted_input(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    await db.commit()
    assert await launch_claimed_input_here(rows.input.id, expected_run_id=uuid4()) is None
    await db.refresh(rows.run)
    assert rows.run.status == "queued" and rows.run.worker_instance_id is None


async def test_worker_suspended_during_state_read_cannot_dispatch_after_lease_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, input_id = uuid4(), uuid4()
    clock = asyncio.get_running_loop().time
    context = JobContext(
        job_id=uuid4(),
        tenant_id=uuid4(),
        org_id=uuid4(),
        actor_id=uuid4(),
        type=site.ROOM_RUN_JOB,
        attempt=1,
        payload={"run_id": str(run_id), "input_id": str(input_id)},
        session=TestSession,
        _progress=AsyncMock(),
    )
    context.lease_deadline = clock() + 90

    async def delayed_read(claim: JobContext, _: UUID, __: UUID | None) -> tuple:
        claim.lease_deadline = clock() - 1
        return "queued", True, service.now(), "chat", True

    launch = AsyncMock()
    monkeypatch.setattr(jobs, "_state", delayed_read)
    monkeypatch.setattr(jobs, "_start", launch)
    assert await jobs.run_job(context) == {"status": "lease_lost"}
    launch.assert_not_awaited()
    assert context.lease_lost.is_set()


@pytest.mark.parametrize(
    ("detector", "required_detector", "expected_type"),
    [
        (LEGACY_LOCAL_DETECTOR_VERSION, "common", site.LEGACY_GATED_ROOM_RUN_JOB),
        (PREVIOUS_LOCAL_DETECTOR_VERSION, "common", site.PREVIOUS_GATED_ROOM_RUN_JOB),
        (LOCAL_DETECTOR_VERSION, "common", site.GATED_ROOM_RUN_JOB),
        (
            "ko-pii-1.15.2+schift-v7-9d9bc145/v1:" + "a" * 64,
            "kr_model",
            site.LEGACY_GATED_ROOM_RUN_JOB,
        ),
        (
            "ko-pii-1.15.2+schift-v7-9d9bc145/v2:" + "a" * 64,
            "kr_model",
            site.PREVIOUS_GATED_ROOM_RUN_JOB,
        ),
        ("ko-pii-1.15.2+schift-v7-9d9bc145/v3:" + "a" * 64, "kr_model", site.GATED_ROOM_RUN_JOB),
    ],
)
async def test_protected_room_handoff_requires_the_pinned_detector_capability(
    db: AsyncSession,
    detector: str,
    required_detector: Literal["common", "kr_model"],
    expected_type: str,
) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    policy = GatePolicy(
        tenant_id=rows.actor.tenant_id,
        mode="enforce",
        configured_mode="enforce",
        detector_version=detector,
        required_detector=required_detector,
    )
    rows.run.metadata_json = {
        **(rows.run.metadata_json or {}),
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
    }
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_policy_version = policy.version
    rows.input.admission_detector_version = detector
    rows.input.admission_inspection_status = "complete"
    ctx = await room_context_for_run(
        db, rows.run.id, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    job = await enqueue_run(db, ctx, run_id=rows.run.id, input_id=rows.input.id)
    assert job.type == expected_type
    await db.commit()
    assert not await service.claim(
        db,
        worker_id="other",
        types=tuple(name for name in site.CHAT_JOBS if name != expected_type),
        lease={},
    )
    correct = await service.claim(db, worker_id="compatible", types=(expected_type,), lease={})
    assert correct is not None and correct.job_id == job.id


async def test_room_pause_releases_the_job_slot_and_keeps_its_recovery_budget(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    job = await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    job.max_attempts = 1
    company = await db.get_one(Tenant, context.tenant_id)
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, False)
    await db.commit()

    legacy = Worker(worker_id="old", maker=TestSession, types=(site.RUN_JOB, site.GATED_RUN_JOB))
    capable = Worker(worker_id="rooms", maker=TestSession, types=(site.ROOM_RUN_JOB,))
    assert await legacy.run_once() == 0
    assert await capable.run_once() == 1
    await capable.drain()
    await db.refresh(job)
    await db.refresh(rows.run)
    assert (job.state, job.locked_by, job.attempts, job.max_attempts) == ("queued", None, 1, 2)
    assert rows.run.status == "queued" and rows.run.worker_instance_id is None
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
    job.run_after = service.now() - timedelta(seconds=1)
    await db.commit()

    renewed = await service.claim(db, worker_id="rooms", types=(site.ROOM_RUN_JOB,), lease={})
    assert renewed is not None and renewed.job_id == job.id and renewed.attempt == 2
    assert not await service.succeed(db, job.id, "rooms", {}, attempt=1)
    current = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    assert current.run_id == rows.run.id


async def test_replacement_room_worker_settles_an_expired_lease_without_repeating_external_work(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    await _pin_input(db, rows)
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id, authz=authz)
    job = await enqueue_run(db, context, run_id=rows.run.id, input_id=rows.input.id)
    first = await service.claim(db, worker_id="lost", types=(site.ROOM_RUN_JOB,), lease={})
    assert first is not None and first.job_id == job.id and first.attempt == 1
    await db.refresh(rows.run)
    rows.run.status = "running"
    old_owner = claim_run_owner(rows.run, "lost")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    job.lease_until = service.now() - timedelta(minutes=1)
    db.add(
        ConversationRunToolReceipt(
            run_id=rows.run.id,
            tool_call_id="external-1",
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            owner_generation=old_owner.generation,
            arguments_sha256="0" * 64,
            tool_name="send",
            effect_kind="external_write",
            status="started",
        )
    )
    await db.commit()

    worker = Worker(worker_id="replacement", maker=TestSession, types=(site.ROOM_RUN_JOB,))
    assert await worker.run_once() == 1
    async with asyncio.timeout(15):
        await worker.drain()

    await db.refresh(job)
    await db.refresh(rows.run)
    await db.refresh(rows.assignment)
    assert (job.state, job.attempts, job.result) == ("succeeded", 2, {"status": "failed"})
    assert (rows.run.status, rows.run.error_code) == ("failed", "recovery_effect_unconfirmed")
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    assert rows.run.recovery_attempts == 0
    assert not await service.succeed(db, job.id, "lost", {}, attempt=1)
    with pytest.raises(RunOwnershipLost):
        await lock_run_fence(db, old_owner)
