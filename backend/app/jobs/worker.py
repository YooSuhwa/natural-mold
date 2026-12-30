"""The worker process: claim due jobs, run their handlers, keep leases alive.

Run as its own process (``python -m app.jobs.worker``; the Compose ``worker`` service).
Each loop claims at most ``concurrency`` jobs in a platform session, then runs each
handler with a session bound to the job's company and requester. A background task
extends the lease every third of it; a handler that raises ``JobFailed(retry=False)`` or
any error after its last attempt ends the job as failed. Leases of a worker that dies
run out and another worker takes the job again (``service.claim``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_runs.site import CHAT_JOBS, RUN_JOBS, serve_runs, stop_serving
from app.database import SessionTenant, platform_session, tenant_sessions
from app.jobs import builtin, registry, service, wake
from app.jobs.context import JobContext
from app.jobs.registry import JobCanceled, JobDeferred, JobFailed
from app.models.job import Job

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        *,
        worker_id: str | None = None,
        concurrency: int = 2,
        poll_seconds: float = 2.0,
        maker: Callable[[], Any] | None = None,
        types: tuple[str, ...] | None = None,
    ) -> None:
        builtin.register_builtin()
        from app.conversation_runs.jobs import register_jobs as register_run_jobs

        register_run_jobs()
        from app.conversation_runs.triggers import register_jobs as register_trigger_jobs

        register_trigger_jobs()
        from app.agent_api.run_jobs import register_jobs as register_api_jobs

        register_api_jobs()
        from app.services.memory_index import register_jobs as register_memory_jobs

        register_memory_jobs()
        from app.services.memory_consolidation import register_jobs as register_consolidation

        register_consolidation()
        from app.tool_gateway.descriptions import register_jobs as register_tool_descriptions

        register_tool_descriptions()
        from app.services.memory_trigger_memo import register_jobs as register_trigger_memo

        register_trigger_memo()
        from app.workflows.runner import register_jobs as register_workflow_jobs

        register_workflow_jobs()
        from app.services.room_generated_result import register_jobs as register_room_files

        register_room_files()
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        known = registry.names()
        self.types = (
            tuple(name for name in known if name not in RUN_JOBS)
            if types is None
            else tuple(name for name in types if name in known)
        )
        if types is not None and set(types) - set(known):
            raise ValueError(f"unknown job types: {sorted(set(types) - set(known))}")
        self.concurrency = concurrency
        self.poll_seconds = poll_seconds
        self._maker = maker
        self._running: set[asyncio.Task[None]] = set()
        self._stop = asyncio.Event()
        self._loop_key = f"worker:{self.worker_id}"
        self._started = service.now()

    def _platform(self) -> Any:
        if self._maker is None:
            return platform_session("jobs.worker")
        return platform_session("jobs.worker", maker=self._maker)

    async def maintain_standby(self) -> None:
        from app.services.goal_sandbox_pool import maintain

        await maintain(self._platform)

    def _company(self, claim: service.Claim) -> Callable[[], Any]:
        tenant = SessionTenant(claim.tenant_id, claim.actor_id)
        if self._maker is None:
            return tenant_sessions(tenant)
        return tenant_sessions(tenant, maker=self._maker)

    def stop(self) -> None:
        self._stop.set()
        wake.wake_here(self._loop_key)

    async def stopping(self) -> None:
        """Wait until the worker was told to stop."""
        await self._stop.wait()

    async def run_once(self, *, heartbeat: bool = False) -> int:
        """Claim and start as many due jobs as there are free slots; returns how many."""
        started = 0
        types = self.types
        if heartbeat and (not types or len(self._running) >= self.concurrency):
            await self._beat_worker()
            return 0
        lease = {name: registry.get(name).lease_seconds for name in types}  # type: ignore[union-attr]
        while not self._stop.is_set() and len(self._running) < self.concurrency:
            async with self._platform() as db:
                if heartbeat:
                    await self._beat_worker(db)
                    heartbeat = False
                    if self._stop.is_set():
                        await db.commit()
                        break
                claims, full_batch = await service.claim_batch(
                    db,
                    worker_id=self.worker_id,
                    types=types,
                    lease=lease,
                    limit=self.concurrency - len(self._running),
                )
            for claim in claims:
                task = asyncio.create_task(self._run(claim))
                self._running.add(task)
                task.add_done_callback(self._release_slot)
            started += len(claims)
            if not full_batch:
                break
        return started

    def _release_slot(self, task: asyncio.Task[None]) -> None:
        was_full = len(self._running) == self.concurrency
        self._running.discard(task)
        if was_full:
            wake.wake_here(self._loop_key)

    async def drain(self) -> None:
        if self._running:
            await asyncio.gather(*self._running, return_exceptions=True)

    async def run_forever(self) -> None:
        logger.info("job worker %s started for %s", self.worker_id, self.types)
        try:
            loop = asyncio.get_running_loop()
            next_beat = 0.0
            with wake.Waiter(self._loop_key, *map(wake.queue_key, self.types)) as woken:
                while not self._stop.is_set():
                    tick = loop.time()
                    heartbeat = tick >= next_beat
                    try:
                        await self.run_once(heartbeat=heartbeat)
                        if heartbeat:
                            next_beat = tick + self.poll_seconds
                    except DBAPIError as error:
                        if not error.connection_invalidated:
                            raise
                        logger.warning("job claim connection lost: %s", type(error.orig).__name__)
                    except OSError as error:
                        logger.warning("job claim connection unavailable: %s", type(error).__name__)
                    await woken.wait(self.poll_seconds)
        finally:
            await self.drain()
            async with self._platform() as db:
                await service.forget_worker(db, self.worker_id)
            logger.info("job worker %s stopped", self.worker_id)

    async def _beat_worker(self, db: AsyncSession | None = None) -> None:
        try:
            async with self._platform() if db is None else contextlib.nullcontext(db) as session:
                await service.record_worker(
                    session,
                    self.worker_id,
                    hostname=socket.gethostname(),
                    types=self.types,
                    started=self._started,
                    commit=db is None,
                )
        except Exception:
            logger.exception("job worker heartbeat failed")
            if db is not None:
                await db.rollback()

    async def _run(self, claim: service.Claim) -> None:
        job_type = registry.get(claim.type)
        assert job_type is not None  # noqa: S101 - claimed only for registered types
        company = self._company(claim)
        async with company() as db:
            payload = await db.scalar(
                select(Job.payload).where(
                    Job.id == claim.job_id,
                    Job.state == "running",
                    Job.locked_by == self.worker_id,
                    Job.attempts == claim.attempt,
                    Job.lease_until > service.queue_clock(db),
                )
            )
            if payload is None:
                return

        loop = asyncio.get_running_loop()
        expiry: asyncio.TimerHandle | None = None

        def watch_deadline(deadline: float) -> None:
            nonlocal expiry
            context.lease_deadline = deadline
            if claim.type in CHAT_JOBS:
                if expiry is not None:
                    expiry.cancel()
                expiry = loop.call_at(deadline, context.lease_lost.set)

        async def beat(progress: int | None = None, note: str | None = None) -> None:
            deadline = loop.time() + job_type.lease_seconds
            async with company() as db:
                answer = await service.heartbeat(
                    db,
                    claim.job_id,
                    self.worker_id,
                    lease_seconds=job_type.lease_seconds,
                    attempt=claim.attempt,
                    progress=progress,
                    note=note,
                )
            if answer is None:
                context.lease_lost.set()
            else:
                watch_deadline(deadline)
                if answer:
                    context._cancel_requested = True  # noqa: SLF001

        context = JobContext(
            job_id=claim.job_id,
            tenant_id=claim.tenant_id,
            org_id=claim.org_id,
            actor_id=claim.actor_id,
            type=claim.type,
            attempt=claim.attempt,
            payload=payload,
            session=company,
            _progress=beat,
        )
        watch_deadline(claim.lease_deadline)
        keeper = asyncio.create_task(self._keep_lease(beat, job_type.lease_seconds))
        try:
            result = await job_type.handler(context)
        except JobDeferred:
            async with company() as db:
                await service.defer_start(db, claim.job_id, self.worker_id, attempt=claim.attempt)
            return
        except JobCanceled:
            async with company() as db:
                await service.canceled(db, claim.job_id, self.worker_id, attempt=claim.attempt)
            return
        except JobFailed as exc:
            async with company() as db:
                await service.fail(
                    db,
                    claim.job_id,
                    self.worker_id,
                    attempt=claim.attempt,
                    code=exc.code,
                    message=str(exc),
                    retry=exc.retry,
                )
            return
        except Exception as exc:
            logger.exception("job %s (%s) failed", claim.job_id, claim.type)
            async with company() as db:
                await service.fail(
                    db,
                    claim.job_id,
                    self.worker_id,
                    attempt=claim.attempt,
                    code="handler_error",
                    message=type(exc).__name__,
                    retry=True,
                )
            return
        finally:
            if expiry is not None:
                expiry.cancel()
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
        if context.lease_lost.is_set():
            return
        async with company() as db:
            await service.succeed(db, claim.job_id, self.worker_id, result, attempt=claim.attempt)

    @staticmethod
    async def _keep_lease(beat: Callable[..., Any], lease_seconds: int) -> None:
        while True:
            await asyncio.sleep(max(lease_seconds / 3, 1))
            try:
                await beat()
            except Exception:
                logger.exception("job lease heartbeat failed")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    from app.config import settings
    from app.observability.langsmith import configure_langsmith
    from app.observability.otlp import check_destinations

    configure_langsmith()
    check_destinations()
    parser = argparse.ArgumentParser(prog="python -m app.jobs.worker")
    parser.add_argument(
        "--types",
        help=(
            "comma-separated job types this worker takes; default: every type except "
            f"the agent run types. A run worker is started with --types {','.join(RUN_JOBS)}"
        ),
    )
    options = parser.parse_args(argv)
    types = tuple(name.strip() for name in options.types.split(",")) if options.types else None
    runs = types is not None and any(name in RUN_JOBS for name in types)
    worker = Worker(
        concurrency=(
            settings.chat_run_worker_concurrency if runs else settings.jobs_worker_concurrency
        ),
        poll_seconds=settings.jobs_poll_seconds,
        types=types,
    )

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, worker.stop)
        await serve(worker)

    asyncio.run(run())


async def serve(worker: Worker) -> None:
    """Run jobs with what agent runs need: workflow agent steps run here, not in the API
    process, so the checkpointer and the default hooks start here too (the app's lifespan
    does the same)."""
    from app.agent_runtime.checkpointer import init_checkpointer, shutdown_checkpointer
    from app.config import settings
    from app.hooks import register_default_hooks
    from app.llm_gateway.guard import drain_search_settlements
    from app.security.production_check import enforce_production_safety
    from app.security.rls_role_check import enforce_rls_role_safety

    enforce_production_safety(settings)
    await enforce_rls_role_safety(settings)
    await init_checkpointer(
        settings.database_url_sync,
        min_size=settings.checkpointer_pool_min_size,
        max_size=settings.checkpointer_pool_max_size,
    )
    register_default_hooks()
    from fastapi import FastAPI

    from app.authz.runtime import close_authz_runtime, open_authz_runtime
    from app.services.room_progress_dispatcher import start_room_progress, stop_room_progress
    from app.services.spend_writer import spend_queue

    await open_authz_runtime(FastAPI())
    await spend_queue.start()
    wake.start()
    start_room_progress()
    runs = any(name in RUN_JOBS for name in worker.types)
    serve_runs(runs)
    stopping = asyncio.create_task(_stop_runs(worker)) if runs else None
    standby = None
    if (
        settings.personal_docker
        and settings.goal_sandbox_warm_pool_enabled
        and any(name in CHAT_JOBS for name in worker.types)
    ):
        standby = asyncio.create_task(worker.maintain_standby())
    try:
        await worker.run_forever()
    finally:
        if standby is not None:
            standby.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await standby
        if stopping is not None:
            stopping.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stopping
        serve_runs(False)
        await stop_room_progress()
        await wake.close()
        await drain_search_settlements()
        await spend_queue.stop()
        await close_authz_runtime()
        await shutdown_checkpointer()


async def _stop_runs(worker: Worker) -> None:
    """On shutdown, end this worker's runs the way an API process ends its own.

    ``run_forever`` waits for its handlers, and a run's handler waits for the run: without
    this a deploy would wait for every answer in progress.
    """
    from app.services.conversation_run_worker import get_run_task_registry

    await worker.stopping()
    stop_serving()
    await get_run_task_registry().shutdown()


if __name__ == "__main__":
    main()
