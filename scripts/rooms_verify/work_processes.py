"""Control only the API and worker owned by a Rooms acceptance scenario."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from ag_ui_acceptance.processes import managed, scrub_logs, wait_ready
from sqlalchemy import select

from app.conversation_runs import site
from app.database import platform_session
from app.models.job import JobWorker


class WorkProcesses:
    def __init__(self, backend: Path, logs: Path, *, observe: bool) -> None:
        self.backend = backend
        self.logs = logs
        self.observe = observe
        # Older revisions can still run the environment preflight. A revision with
        # Rooms jobs must advertise the dedicated capability on every test worker.
        self.job_types = site.CHAT_JOBS
        if observe and "conversation.room.run@v1" not in self.job_types:
            raise RuntimeError("The staged revision does not advertise the Rooms worker capability")
        self.probes = Path(__file__).resolve().parent
        self.env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"ROOMS_FIXTURE_ADMIN_URL", "MIGRATION_DATABASE_URL"}
        }
        self._running = {}
        self.history = []

    async def _start(self, name: str, argv: list[str], *, mutation: bool = False) -> None:
        expected_types = argv[-1].split(",") if name == "worker" else []
        if name in self._running:
            current = self._running[name][2]
            if current["omission"] != mutation or current["requested_types"] != expected_types:
                raise RuntimeError("Stop the current worker before switching its test mode")
            return
        launch = [sys.executable, "-m"]
        if self.observe:
            launch = [sys.executable, str(self.probes / "work_runtime_observer.py")]
        if mutation:
            if not self.observe or name != "worker":
                raise ValueError("The omission probe requires a separately observed worker")
            launch.insert(1, str(self.probes / "work_omission_worker.py"))
        label = f"{len(self.history):02d}-{name}"
        owner = ExitStack()
        proc, log = owner.enter_context(
            managed(label, [*launch, *argv], self.backend, self.env, self.logs)
        )
        entry = {
            "role": name,
            "pid": proc.pid,
            "module": argv[0],
            "omission": mutation,
            "requested_types": expected_types,
        }
        self._running[name] = proc, owner, entry
        self.history.append(entry)
        try:
            readiness = (
                {"url": self.env["ROOMS_API_BASE"] + "/api/health"}
                if name == "api"
                else {"marker": "started for"}
            )
            await asyncio.to_thread(wait_ready, proc, log, self.env, timeout=150, **readiness)
            if name == "worker":
                # A startup log precedes the heartbeat used by execution placement. Wait for
                # this *new* process to advertise all chat job versions in the real queue.
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    async with platform_session("jobs.worker") as db:
                        types = await db.scalar(
                            select(JobWorker.job_types).where(
                                JobWorker.worker_id.like(f"%-{proc.pid}-%")
                            )
                        )
                    if types and set(expected_types) == set(types):
                        entry["heartbeat_types"] = types
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("No compatible heartbeat from the new worker")
        except BaseException:
            await self._stop(name, kill=True)
            print(scrub_logs(log, self.env), file=sys.stderr)
            raise

    async def _stop(self, name: str, *, kill: bool = False) -> None:
        owned = self._running.pop(name, None)
        if owned is None:
            return
        proc, group, entry = owned
        try:
            if kill:
                proc.send_signal(signal.SIGKILL)
        finally:
            await asyncio.to_thread(group.close)
            entry.update(
                stopped=True,
                returncode=proc.returncode,
                sigkill_requested=kill,
                forced=proc.returncode == -signal.SIGKILL,
            )

    async def start(self, *, mutation: bool = False) -> None:
        await self._start(
            "worker",
            ["app.jobs.worker", "--types", ",".join(self.job_types)],
            mutation=mutation,
        )

    async def start_legacy_chat(self) -> None:
        """Register a real worker serving only the three pre-Rooms chat job types."""
        legacy = (site.RUN_JOB, site.LEGACY_GATED_RUN_JOB, site.GATED_RUN_JOB)
        await self._start("worker", ["app.jobs.worker", "--types", ",".join(legacy)])

    async def stop(self, *, kill: bool = False) -> None:
        await self._stop("worker", kill=kill)

    async def restart(self, *, kill: bool = False) -> None:
        await self.stop(kill=kill)
        await self.start()

    async def start_api(self) -> None:
        await self._start(
            "api",
            [
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                self.env["E2E_BACKEND_PORT"],
                "--no-access-log",
            ],
        )

    async def stop_api(self, *, kill: bool = False) -> None:
        await self._stop("api", kill=kill)

    async def restart_api(self, *, kill: bool = False) -> None:
        await self.stop_api(kill=kill)
        await self.start_api()

    async def close(self) -> None:
        try:
            await self.stop()
        finally:
            await self.stop_api()
