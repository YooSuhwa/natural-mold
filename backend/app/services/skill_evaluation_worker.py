from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Protocol

import anyio
from fastapi import HTTPException
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_builder.eval_cancellation import EvalRunCancelled
from app.config import settings
from app.database import SessionScopeError, async_session
from app.database_errors import CONNECTION_ERRORS
from app.exceptions import AppError
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_llm import LlmSkillEvaluationEvaluator
from app.services.skill_evaluation_queue import (
    KINDS,
    SkillEvaluationQueue,
    SkillEvaluationQueueFull,
    SkillEvaluationQueueItem,
)
from app.services.skill_evaluation_service import effective_run_timeout_seconds
from app.services.skill_evaluation_usage_ledger import record_evaluation_usage_nonfatal
from app.services.skill_evaluation_worker_leader import (
    own_evaluation,
    release_skill_evaluation_worker_leader,
    still_leader,
    supports_recovery_locks,
    try_acquire_skill_evaluation_worker_leader,
)
from app.services.skill_evaluation_worker_outcomes import (
    cancel_if_requested,
    mark_agent_start_failed,
    mark_execution_error_failed,
    mark_timeout_failed,
    record_completed_audit,
)
from app.services.skill_evaluation_worker_state import (
    build_context,
    claim_queued,
    confirm_agent_start,
    load_run,
    mark_cancelled,
    mark_completed,
    mark_grading,
    mark_running,
    record_run_audit,
)
from app.services.skill_evaluation_worker_tenants import (
    company_session,
    mark_interrupted_runs,
    queued_evaluations,
    reconcile_interrupted_by_company,
    running_evaluations,
)
from app.services.skill_evaluation_worker_types import (
    SkillEvaluationEvaluator,
    SkillEvaluationExecutionError,
)

logger = logging.getLogger(__name__)

_POLL_SECONDS = 2.0
_RECOVERY_SECONDS = 30.0


class SkillEvaluationSessionFactory(Protocol):
    """Construct an async session, including project-specific subclasses."""

    def __call__(self) -> AsyncSession: ...


@dataclass(slots=True)
class SkillEvaluationWorker(SkillEvaluationQueue):
    evaluator: SkillEvaluationEvaluator = field(default_factory=LlmSkillEvaluationEvaluator)
    queue_max_size: int = field(default_factory=lambda: settings.skill_evaluation_queue_max_size)
    max_concurrent: int = field(default_factory=lambda: settings.skill_evaluation_max_concurrent)
    agent_max_concurrent: int = field(
        default_factory=lambda: settings.skill_agent_evaluation_max_concurrent
    )
    _session_factory: SkillEvaluationSessionFactory | None = field(default=None, init=False)
    _task: asyncio.Task[None] | None = field(default=None, init=False)
    _active_tasks: set[asyncio.Task[None]] = field(default_factory=set, init=False)
    _semaphores: dict[str, asyncio.Semaphore] = field(default_factory=dict, init=False)
    _turn: int = field(default=0, init=False)
    _stopping: asyncio.Event | None = field(default=None, init=False)
    standby: bool = field(default=False, init=False)
    _holds_leader_lock: bool = field(default=False, init=False)

    async def start(
        self,
        session_factory: SkillEvaluationSessionFactory | None = None,
        *,
        reconcile_stale: bool = False,
    ) -> bool:
        """Return current leadership. A standby keeps watching until stop()."""
        if not settings.skill_evaluation_enabled:
            return False
        if self._task is not None and not self._task.done():
            return not self.standby
        if session_factory is not None:
            self._session_factory = session_factory
        owns_database = self._session_factory is None or self._session_factory is async_session
        self.standby = owns_database and not await try_acquire_skill_evaluation_worker_leader()
        self._holds_leader_lock = owns_database and not self.standby
        try:
            if reconcile_stale and not self.standby:
                await self.reconcile_stale_runs(self._session_factory)
            self._stopping = asyncio.Event()
            self._wake = asyncio.Event()
            self._semaphores = {kind: asyncio.Semaphore(self._limit(kind)) for kind in KINDS}
            self._task = asyncio.create_task(
                self._serve(self._stopping, reconcile_stale), name="skill-evaluation-worker"
            )
        except BaseException:
            if self._holds_leader_lock:
                self._holds_leader_lock = False
                await release_skill_evaluation_worker_leader()
            raise
        return not self.standby

    async def stop(self, *, timeout_seconds: float = 10.0) -> None:
        if self._stopping is not None:
            self._stopping.set()
        if self._wake is not None:
            self._wake.set()
        task = self._task
        if task is None:
            return
        try:
            await asyncio.wait_for(task, timeout=timeout_seconds)
        except TimeoutError:
            pass
        finally:
            await self._drain()
            self._task = None
            self._semaphores.clear()
            self._stopping = None
            self._wake = None

    async def _serve(self, stopping: asyncio.Event, reconcile_stale: bool) -> None:
        try:
            await self._loop(stopping, reconcile_stale)
        finally:
            await self._drain()

    async def _drain(self) -> None:
        with anyio.CancelScope(shield=True):
            for active_task in self._active_tasks:
                active_task.cancel()
            if self._active_tasks:
                await asyncio.gather(*self._active_tasks, return_exceptions=True)
            self._active_tasks.clear()
            if self._holds_leader_lock:
                await self._step_down()

    async def reconcile_stale_runs(
        self,
        session_factory: SkillEvaluationSessionFactory | None = None,
    ) -> int:
        """8.9: list companies with interrupted runs, then fail them per company."""
        return await reconcile_interrupted_by_company(session_factory or self._session_factory)

    async def run_once(
        self, db: AsyncSession, run_id: uuid.UUID, *, kind: str = "answer"
    ) -> SkillEvaluationRun | None:
        async with own_evaluation(db, run_id) as acquired:
            if not acquired:
                return None
            return await self._run_owned(db, run_id, kind=kind)

    async def _run_owned(
        self, db: AsyncSession, run_id: uuid.UUID, *, kind: str = "answer"
    ) -> SkillEvaluationRun | None:
        run = await load_run(db, run_id)
        if run is None or run.kind != kind or kind not in KINDS:
            return None
        if run.status == "cancelled":
            return run
        if run.status != "queued":
            raise SkillEvaluationExecutionError(f"run is not queued: {run.status}")

        try:
            context = await build_context(db, run)
            if not await claim_queued(db, run):
                return None
            if kind == "agent" and not await confirm_agent_start(db, run, context):
                return run
        except (
            SkillEvaluationExecutionError,
            AppError,
            HTTPException,
            SessionScopeError,
            ValueError,
        ) as exc:
            if kind == "agent":
                if await claim_queued(db, run):
                    await mark_agent_start_failed(db, run)
            elif isinstance(exc, SkillEvaluationExecutionError):
                if await claim_queued(db, run):
                    await mark_execution_error_failed(db, run, exc)
            else:
                raise
            return run
        await mark_running(db, run)
        await record_run_audit(db, run, "skill_evaluation.run_start")
        if kind == "agent":
            from app.skills.intake import agent_run

            await db.commit()
            return await agent_run.execute(db, context, run)
        await mark_grading(db, run)
        await db.commit()
        await asyncio.sleep(0)
        try:
            await db.refresh(run)
        except PoolTimeoutError:
            await db.rollback()
            await db.refresh(run)
        if run.status == "cancelled":
            return run
        if context.config.get("v") == 2:
            from app.skills.intake.paid import execute

            return await execute(db, context, run)
        run_timeout = effective_run_timeout_seconds(
            len(context.evals), uses_baseline_comparison=context.baseline_comparison
        )
        try:
            result = await asyncio.wait_for(
                self.evaluator.evaluate(db, context),
                timeout=run_timeout,
            )
        except EvalRunCancelled:
            await mark_cancelled(db, run)
            await db.flush()
            return run
        except TimeoutError:
            await mark_timeout_failed(db, run, timeout_seconds=run_timeout)
            return run
        except SkillEvaluationExecutionError as exc:
            await mark_execution_error_failed(db, run, exc)
            return run
        except ValueError as exc:
            await mark_execution_error_failed(db, run, SkillEvaluationExecutionError(str(exc)))
            return run

        if await cancel_if_requested(db, run):
            return run

        if not await mark_completed(db, run, result):
            if await cancel_if_requested(db, run):
                return run
            raise SkillEvaluationExecutionError(f"run completion conflicted: {run.status}")
        await record_completed_audit(db, run, result)
        await db.flush()
        return run

    @staticmethod
    async def _record_usage_ledger_after_commit(
        run: SkillEvaluationRun, tenant_id: uuid.UUID | None
    ) -> None:
        """Best-effort skill-axis usage event for a COMMITTED completed run.

        Runs in its own session after the completion is durable — the run's FK
        target already exists, and CancelledError here can't unwind the run.
        """

        if run.kind != "answer" or run.status != "completed":
            return
        usage = run.usage
        if not isinstance(usage, dict):
            return
        await record_evaluation_usage_nonfatal(
            tenant_id=tenant_id,
            skill_id=run.skill_id,
            user_id=run.user_id,
            evaluation_run_id=run.id,
            model_name=run.runner_model,
            usage=usage,
        )

    async def mark_interrupted_runs(self, db: AsyncSession) -> int:
        return await mark_interrupted_runs(db)

    def _limit(self, kind: str) -> int:
        return max(1, self.max_concurrent if kind == "answer" else self.agent_max_concurrent)

    def _available(self, kind: str) -> bool:
        lane = self._lane(kind)
        return len(lane.active) + len(lane.inherited) < self._limit(kind)

    def _ready_kind(self) -> str | None:
        for kind in KINDS[self._turn :] + KINDS[: self._turn]:
            if self._lane(kind).pending and self._available(kind):
                return kind
        return None

    async def _refill(self, *, kind: str = "answer") -> None:
        room = self._room(kind)
        if room <= 0:
            return
        lane = self._lane(kind)
        known = lane.pending.keys() | lane.active | lane.deferred | lane.inherited.keys()
        for job, tenant, user in await queued_evaluations(
            room, self._session_factory, kind=kind, exclude=known
        ):
            if self._room(kind) <= 0:
                break
            self.enqueue(job, tenant_id=tenant, user_id=user, kind=kind)

    async def _refresh(self, *, periodic: bool) -> None:
        if periodic:
            inherited = await running_evaluations(self._session_factory)
            for lane in self._lanes.values():
                lane.deferred.clear()
                lane.inherited.clear()
            for job, kind, company in inherited:
                lane = self._lane(kind)
                if job not in lane.active:
                    lane.inherited[job] = company
                    lane.pending.pop(job, None)
        for kind, lane in self._lanes.items():
            if periodic or lane.refill:
                lane.refill = False
                if self._available(kind) and (periodic or not lane.pending):
                    await self._refill(kind=kind)

    async def _step_down(self) -> None:
        self.standby = True
        self._holds_leader_lock = False
        await release_skill_evaluation_worker_leader()

    async def _campaign(self, stopping: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stopping.wait(), _POLL_SECONDS)
        except TimeoutError:
            if not stopping.is_set() and await try_acquire_skill_evaluation_worker_leader():
                self._holds_leader_lock = True
                self.standby = False

    def _finished(self, item: SkillEvaluationQueueItem, task: asyncio.Task[None]) -> None:
        self.finish(item)
        self._active_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._lane(item.kind).deferred.add(item.run_id)
            logger.error(
                "Evaluation worker failed run_id=%s kind=%s",
                item.run_id,
                item.kind,
                exc_info=error if item.kind == "answer" else None,
            )

    async def _loop(self, stopping: asyncio.Event, reconcile_stale: bool) -> None:
        loop = asyncio.get_running_loop()
        next_scan = 0.0
        next_recovery = loop.time() + _RECOVERY_SECONDS
        while not stopping.is_set():
            if self.standby:
                await self._campaign(stopping)
                next_scan = next_recovery = 0.0
                continue
            periodic = loop.time() >= next_scan
            if self._holds_leader_lock and (
                periodic or any(lane.refill for lane in self._lanes.values())
            ):
                if not await still_leader():
                    await self._step_down()
                    continue
                try:
                    if (
                        reconcile_stale
                        and supports_recovery_locks()
                        and loop.time() >= next_recovery
                    ):
                        await self.reconcile_stale_runs(self._session_factory)
                        next_recovery = loop.time() + _RECOVERY_SECONDS
                    await self._refresh(periodic=periodic)
                except CONNECTION_ERRORS:
                    logger.exception("Could not refresh the evaluation queue")
                    await self._step_down()
                    continue
                if periodic:
                    next_scan = loop.time() + _POLL_SECONDS
            if stopping.is_set():
                break
            kind = self._ready_kind()
            if kind is None:
                wake = self._wake
                if wake is None:
                    return
                timeout = max(0, next_scan - loop.time()) if self._holds_leader_lock else None
                try:
                    await asyncio.wait_for(wake.wait(), timeout)
                except TimeoutError:
                    continue
                wake.clear()
                continue
            if self._holds_leader_lock and not await still_leader():
                await self._step_down()
                continue
            if stopping.is_set():
                break
            item = self.pop_next(kind=kind)
            if item is None:
                continue
            self._turn = (KINDS.index(kind) + 1) % len(KINDS)
            task = asyncio.create_task(self._execute_run(item))
            task.add_done_callback(lambda done, popped=item: self._finished(popped, done))
            self._active_tasks.add(task)
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)

    async def _execute_run(self, item: SkillEvaluationQueueItem) -> None:
        semaphore = self._semaphores.get(item.kind)
        if semaphore is not None:
            async with semaphore:
                await self._execute_run_with_session(item)
            return
        await self._execute_run_with_session(item)

    async def _execute_run_with_session(self, item: SkillEvaluationQueueItem) -> None:
        """One queue item, one company session (8.8): items never share a session."""
        run_id = item.run_id
        run: SkillEvaluationRun | None = None
        async with company_session(item.tenant_id, item.user_id, maker=self._session_factory) as db:
            try:
                if item.kind == "agent":
                    run = await self.run_once(db, run_id, kind="agent")
                else:
                    run = await self.run_once(db, run_id)
            except SkillEvaluationExecutionError as exc:
                await db.rollback()
                self._lane(item.kind).deferred.add(run_id)
                logger.warning(
                    "skill evaluation run skipped run_id=%s error=%s", run_id, exc.reason_code
                )
                return
            await db.commit()
        if run is None:
            self._lane(item.kind).deferred.add(run_id)
        else:
            await self._record_usage_ledger_after_commit(run, item.tenant_id)


skill_evaluation_worker = SkillEvaluationWorker()

__all__ = ["SkillEvaluationQueueFull", "SkillEvaluationWorker", "skill_evaluation_worker"]
