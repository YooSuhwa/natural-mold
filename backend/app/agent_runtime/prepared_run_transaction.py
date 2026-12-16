"""Atomic materialize -> mark -> commit -> activate -> schedule (parent Task 10, I15).

Inside one canonical gateway transaction: lock the queued run (Tenant ->
Organization -> owner memberships -> Agent lifecycle -> Conversation -> Run),
*then* resolve the preparation inputs through the caller's
``prepare_inputs(db, run)`` (so every input is read under those locks), build
and stage the complete lease, close the transient preparation resources, write
the non-secret marker pair (``runtime_materialized_at`` + digest) and
``queued -> running`` together, flush and commit. Only then is the lease
activated and handed to the scheduling hook.

Failure matrix (cleanup is shielded, time-bounded and never replaces the
original error):

* before commit (resolve, prepare, transient close, flush, commit, cancel):
  transient closers run exactly once each, the transaction rolls back and the
  reservation is terminalized (lease closed exactly once). If commit was
  attempted, a fresh gateway session fails the row with
  ``prepared_run_commit_in_doubt`` when it finds our exact marker committed.
* after commit (activation or scheduling): the lease is terminalized, then a
  fresh gateway session durably fails the run (``prepared_run_activation_failed``
  / ``prepared_run_schedule_failed``) through the injected ``fail_running``.
  A marker without a live lease fails every later acquire with
  ``prepared_run_lease_missing``; it is never rebuilt.
* a failure after ``reserve`` but before commit leaves the row ``queued`` with
  a retired run ID: the caller (internal I16) must durably fail that row.

Run-state writes are injected by the service layer (``agent_runtime`` must not
import ``app.services``); the scheduling hook is the caller's (internal I20
consumes the activated lease without this module importing it).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.lease_dispatch_permit import SessionFactory
from app.agent_runtime.prepared_run_inputs import MaterializerSeams, PreparationInputs
from app.agent_runtime.prepared_run_materializer import Trace, materialize_prepared_lease
from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.agent_runtime.prepared_run_support import OnceCloser, bounded_cleanup
from app.agent_runtime.runtime_config import PreparedRunBinding, PreparedRunLease
from app.agent_runtime.tool_manifest import pins_new_manifest, stored_manifest, with_manifest
from app.authz.conversation_run_scope import RunExecutionTarget, lock_executable_run
from app.authz.room_execution_context import RoomExecutionContext
from app.models.conversation_run import ConversationRun

RUN_NOT_MATERIALIZABLE = "prepared_run_not_materializable"
ACTIVATION_FAILED = "prepared_run_activation_failed"
SCHEDULE_FAILED = "prepared_run_schedule_failed"
COMMIT_IN_DOUBT = "prepared_run_commit_in_doubt"
PrepareInputs = Callable[[AsyncSession, ConversationRun], Awaitable[PreparationInputs]]
MarkRunning = Callable[[AsyncSession, ConversationRun], Awaitable[Any]]
FailRunning = Callable[[AsyncSession, ConversationRun, str], Awaitable[Any]]
Schedule = Callable[[PreparedRunLease], Awaitable[None]]

logger = logging.getLogger(__name__)


class PreparedRunTransactionError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _noop(_event: str) -> None:
    return None


def _binding(target: RunExecutionTarget, inputs: PreparationInputs) -> PreparedRunBinding:
    conversation = target.conversation
    context = conversation.context
    room = inputs.room_context
    if room != (context if isinstance(context, RoomExecutionContext) else None):
        raise PreparedRunTransactionError(RUN_NOT_MATERIALIZABLE)
    if room is not None and (
        (room.tenant_id, room.org_id, room.user_id)
        != (context.tenant_id, context.org_id, context.user_id)
        or room.agent_id != conversation.agent_id
        or room.conversation_id != conversation.conversation_id
        or room.run_id != target.run_id
        or inputs.thread_id != str(room.conversation_id)
    ):
        raise PreparedRunTransactionError(RUN_NOT_MATERIALIZABLE)
    return PreparedRunBinding(
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        user_id=context.user_id,
        agent_id=conversation.agent_id,
        conversation_id=conversation.conversation_id,
        run_id=target.run_id,
        thread_id=inputs.thread_id,
        independent_job=inputs.independent_job,
        room_context=room,
    )


async def _fail_durably(
    session_factory: SessionFactory,
    target: RunExecutionTarget,
    fail_running: FailRunning,
    code: str,
    digest: str,
) -> None:
    """Re-enter the gateway in a fresh session and fail our exact marked run."""

    async with session_factory() as db:
        run = await lock_executable_run(db, target)
        if run is None or run.status != "running" or run.runtime_materialization_sha256 != digest:
            await db.rollback()
            return
        await fail_running(db, run, code)
        await db.commit()


async def materialize_and_activate(
    db: AsyncSession,
    target: RunExecutionTarget,
    *,
    prepare_inputs: PrepareInputs,
    mark_running: MarkRunning,
    fail_running: FailRunning,
    schedule: Schedule,
    session_factory: SessionFactory,
    seams: MaterializerSeams | None = None,
    trace: Trace = _noop,
) -> PreparedRunLease:
    """Materialize, mark and commit atomically, then activate and schedule."""

    timer = _PhaseTimer(trace)
    trace = timer.mark
    registry = get_prepared_run_registry()
    transient = OnceCloser()
    lease: PreparedRunLease | None = None
    commit_attempted = False

    def fail(code: str, digest: str) -> Callable[[], Awaitable[None]]:
        return lambda: _fail_durably(session_factory, target, fail_running, code, digest)

    def terminalize() -> Awaitable[Any]:
        return registry.terminalize(target.run_id)

    try:
        run = await lock_executable_run(db, target)
        if run is None or run.status != "queued" or run.runtime_materialized_at is not None:
            raise PreparedRunTransactionError(RUN_NOT_MATERIALIZABLE)
        trace("locks")
        inputs = await prepare_inputs(db, run)
        for closer in inputs.transient_closers:
            transient.add(closer)
        trace("prepare_inputs")
        materialized = await materialize_prepared_lease(
            _binding(target, inputs),
            inputs,
            session_factory=session_factory,
            seams=seams,
            trace=trace,
            tool_manifest=stored_manifest(run.metadata_json),
            pin_tool_manifest=pins_new_manifest(run.source, run.metadata_json),
        )
        lease = materialized.lease
        await transient()
        trace("close_transient")
        if materialized.tool_manifest is not None:
            run.metadata_json = with_manifest(run.metadata_json, materialized.tool_manifest)
        run.runtime_materialized_at = datetime.now(UTC)
        run.runtime_materialization_sha256 = lease.digest
        await mark_running(db, run)
        trace("marker_running")
        await db.flush()
        commit_attempted = True
        await db.commit()
        trace("commit")
    except BaseException:
        try:
            await bounded_cleanup(transient, label="transient")
            await bounded_cleanup(db.rollback, label="rollback")
        finally:
            if lease is not None:
                await bounded_cleanup(terminalize, label="lease")
                if commit_attempted:
                    await bounded_cleanup(fail(COMMIT_IN_DOUBT, lease.digest), label="in_doubt")
        raise
    code = ACTIVATION_FAILED
    try:
        registry.activate(target.run_id, token=lease.token, digest=lease.digest)
        trace("activate")
        code = SCHEDULE_FAILED
        await schedule(lease)
        trace("schedule")
    except BaseException:
        try:
            await bounded_cleanup(terminalize, label="lease")
        finally:
            await bounded_cleanup(fail(code, lease.digest), label="durable_fail")
        raise
    timer.log(target.run_id)
    return lease


class _PhaseTimer:
    """Milliseconds per lease phase, logged like ``agent_prepare_timing`` (D1).

    The compile phases (``probe_compile``, ``compile_children``, ``compile_root``) are what
    a graph cache would save; this is how a real deployment measures them first.
    """

    def __init__(self, trace: Trace) -> None:
        self._trace = trace
        self._started = self._last = time.perf_counter()
        self.timings: dict[str, int] = {}

    def mark(self, phase: str) -> None:
        now = time.perf_counter()
        self.timings[f"{phase}_ms"] = int((now - self._last) * 1000)
        self._last = now
        self._trace(phase)

    def log(self, run_id: object) -> None:
        total = int((time.perf_counter() - self._started) * 1000)
        payload = " ".join(
            f"{key}={value}" for key, value in {**self.timings, "total_ms": total}.items()
        )
        message = f"prepared_lease_timing run_id={run_id} {payload}"
        logger.debug(message)
        if total >= 250:
            logger.info(message)
