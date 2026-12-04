"""Keep two production UI sessions open across a single S17 file's revisions and revocation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ag_ui_acceptance.processes import command, managed, wait_ready
from work_browser import browser_env

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


class BrowserJourney:
    def __init__(self, process: asyncio.subprocess.Process, log: Path) -> None:
        self.process = process
        self.log = log
        self.observations: dict[str, dict] = {}

    async def step(self, name: str, **fields: Any) -> dict:
        process = self.process
        if process.stdin is None or process.stdout is None:
            raise RuntimeError("The browser observation channel was not opened")
        async with asyncio.timeout(
            150 if name in {"instructions", "attribution", "metadata"} else 90
        ):
            if name != "ready":
                process.stdin.write(json.dumps({**fields, "step": name}).encode() + b"\n")
                await process.stdin.drain()
            reply = await process.stdout.readline()
        if not reply:
            # Playwright's assertion text can include the whole authenticated page.
            with self.log.open(errors="replace") as source:
                sites = {
                    match.group(0)
                    for line in source
                    if (match := re.search(r"file_s17_[a-z_]+\.mjs:\d+:\d+", line))
                }
            raise RuntimeError(f"Browser exited before {name} at {sorted(sites)}")
        report = json.loads(reply)
        if report.get("step") != name or report.get("ok") is not True or not report.get("observed"):
            raise AssertionError(f"Browser did not verify {name}")
        self.observations[name] = report["observed"]
        return self.observations[name]


@asynccontextmanager
async def browser_journey(fixture: WorkFixture) -> AsyncIterator[BrowserJourney]:
    web = Path(os.environ["ROOMS_BROWSER_FRONTEND"])
    logs = Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).parent
    origin = os.environ["CORS_ALLOWED_ORIGINS"]
    output = Path(os.environ["ROOMS_BROWSER_OUTPUT"])
    await asyncio.to_thread(output.mkdir, mode=0o700, parents=True, exist_ok=False)
    env = browser_env()
    await asyncio.to_thread(command, "web-preflight", ["pnpm", "preflight"], web, env, logs)
    await asyncio.to_thread(command, "web-build", ["pnpm", "build"], web, env, logs, timeout=900)
    serve = [
        "pnpm",
        "exec",
        "next",
        "start",
        "--hostname",
        "127.0.0.1",
        "--port",
        os.environ["E2E_FRONTEND_PORT"],
    ]
    with managed("file-s17-web", serve, web, env, logs) as (server, server_log):
        await asyncio.to_thread(
            wait_ready, server, server_log, env, url=f"{origin}/login", timeout=150
        )
        with (
            tempfile.NamedTemporaryFile(mode="w", dir=logs) as state,
            (logs / "browser.log").open("wb") as log,
        ):
            json.dump(
                {
                    "app_url": origin,
                    "api_url": fixture.api_base,
                    "room_id": str(fixture.room_id),
                    "org_id": str(fixture.org_id),
                    "requester": fixture.identities.accounts["requester"],
                    "reader": fixture.identities.accounts["outsider"],
                    "manager": fixture.identities.accounts["manager"],
                    "output": str(output),
                },
                state,
            )
            state.flush()
            process = await asyncio.create_subprocess_exec(
                "node",
                str(Path(__file__).with_name("file_s17_browser.mjs")),
                state.name,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=log,
                cwd=web,
                env=env,
            )
            journey = BrowserJourney(process, logs / "browser.log")
            try:
                await journey.step("ready")
                yield journey
            finally:
                if process.stdin:
                    process.stdin.close()
                try:
                    async with asyncio.timeout(10):
                        await process.wait()
                except TimeoutError:
                    process.kill()
                    await process.wait()
            if process.returncode:
                raise AssertionError("The browser did not close its sessions cleanly")
