"""Two independently restartable loopback API replicas and one compatible process worker."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from ag_ui_acceptance.processes import command, managed, scrub_logs, wait_ready
from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, web
from aiohttp.test_utils import TestServer
from room_fga_write_delay import _headers
from timeline_observation import TimelineObservations
from work_browser import browser_env
from work_processes import WorkProcesses


class TimelineStack:
    def __init__(self, *, observe: bool) -> None:
        self.api_bases = (os.environ["ROOMS_API_BASE"], os.environ["ROOMS_SECOND_API_BASE"])
        self.backend = Path(os.environ["MOLDY_BACKEND_SOURCE_ROOT"])
        readings = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
        self.logs = readings.parent
        self.worker = WorkProcesses(self.backend, self.logs, observe=False)
        self.history: list[dict[str, Any]] = []
        self._replicas: dict[int, ExitStack] = {}
        self._observe = observe
        self._authz_unavailable = False
        self._proxy = False
        self.denied_authz_calls = 0
        self._observations = None
        if observe:
            self._observations = TimelineObservations(
                readings, self.worker.env["DATABASE_URL_SYNC"]
            )

    async def start_replica(self, index: int, *, environment: dict[str, str] | None = None) -> None:
        if index not in (0, 1) or index in self._replicas:
            raise ValueError("Expected a stopped replica in this timeline stack")
        origin = urlsplit(self.api_bases[index])
        if origin.hostname != "127.0.0.1" or not origin.port:
            raise ValueError("Timeline API must use a dynamically bound loopback port")
        env = {**self.worker.env, **(environment or {}), "ROOMS_REPLICA_INDEX": str(index)}
        target = (
            ["--factory", "timeline_observation_api:create_app"]
            if self._observe
            else ["app.main:app"]
        )
        argv = [
            sys.executable,
            "-m",
            "uvicorn",
            *target,
            "--host",
            "127.0.0.1",
            "--port",
            str(origin.port),
            "--no-access-log",
        ]
        label = f"replica-{index}-{len(self.history)}"
        owner = ExitStack()
        proc, log = owner.enter_context(managed(label, argv, self.backend, env, self.logs))
        self._replicas[index] = owner
        self.history.append({"replica": index, "pid": proc.pid, "stopped": False})
        try:
            await asyncio.to_thread(
                wait_ready, proc, log, env, url=f"{self.api_bases[index]}/api/health", timeout=150
            )
        except BaseException:
            await self.stop_replica(index)
            print(scrub_logs(log, env), file=sys.stderr)
            raise

    async def stop_replica(self, index: int) -> None:
        owner = self._replicas.pop(index, None)
        if owner:
            await asyncio.to_thread(owner.close)
            for entry in reversed(self.history):
                if entry["replica"] == index:
                    entry["stopped"] = True
                    break

    async def restart_replica(self, index: int) -> None:
        await self.stop_replica(index)
        await self.start_replica(index)

    @property
    def observations(self) -> TimelineObservations:
        if self._observations is None:
            raise RuntimeError("Start the timeline stack with observations enabled")
        return self._observations

    async def measure(self) -> dict:
        return await self.observations.measure()

    async def commit_time(self, room_id: UUID, message_id: UUID) -> int:
        return await self.observations.commit_time(room_id, message_id)

    async def verify_transcripts(self, transcripts: list[list[dict]]) -> int:
        """Validate received AG-UI events, including prefixes interrupted by disconnect."""
        if not transcripts or not all(transcripts):
            raise AssertionError("Every successful observation run must supply its own transcript")
        script = Path(__file__).with_name("timeline_verify_transcripts.mjs")
        with tempfile.NamedTemporaryFile(mode="w", dir=self.logs, prefix="sdk-") as temp:
            json.dump(transcripts, temp)
            temp.flush()
            await asyncio.to_thread(
                command,
                "room-observation-sdk",
                ["node", str(script), temp.name],
                self.backend.parent / "frontend",
                browser_env(),
                self.logs,
            )
        return len(transcripts)

    @asynccontextmanager
    async def authorization_outage(self) -> AsyncIterator[None]:
        if not self._proxy or self._authz_unavailable:
            raise RuntimeError("A healthy proxy is required for this isolated outage")
        self._authz_unavailable = True
        try:
            yield
        finally:
            self._authz_unavailable = False

    @asynccontextmanager
    async def authority(self, *, faultable: bool) -> AsyncIterator[None]:
        self._proxy = faultable
        if not faultable:
            yield
            return
        upstream = self.worker.env["OPENFGA_API_URL"].rstrip("/")
        if urlsplit(upstream).hostname != "127.0.0.1":
            raise ValueError("Expected the owned loopback OpenFGA origin")
        async with ClientSession(
            timeout=ClientTimeout(total=15),
            auto_decompress=False,
            cookie_jar=DummyCookieJar(),
            trust_env=False,
        ) as client:

            async def forward(request: web.Request) -> web.Response:
                if self._authz_unavailable:
                    self.denied_authz_calls += 1
                    return web.Response(status=503)
                async with client.request(
                    request.method,
                    upstream + request.path_qs,
                    headers=_headers(request.headers),
                    data=await request.read(),
                    allow_redirects=False,
                ) as response:
                    return web.Response(
                        status=response.status,
                        headers=_headers(response.headers),
                        body=await response.read(),
                    )

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", forward)
            async with TestServer(app, host="127.0.0.1") as server:
                self.worker.env["OPENFGA_API_URL"] = str(server.make_url("")).rstrip("/")
                try:
                    yield
                finally:
                    self.worker.env["OPENFGA_API_URL"] = upstream

    async def close(self) -> None:
        try:
            await self.worker.close()
        finally:
            try:
                await self.stop_replica(1)
            finally:
                await self.stop_replica(0)
