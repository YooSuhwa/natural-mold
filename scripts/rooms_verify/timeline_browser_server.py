"""Serve the frontend from the same staged revision as the two native API replicas."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from ag_ui_acceptance.processes import command, managed, wait_ready
from work_browser import browser_env


@dataclass(frozen=True)
class BrowserServer:
    web: Path
    env: dict[str, str]
    logs: Path
    origin: str


@asynccontextmanager
async def production_web() -> AsyncIterator[BrowserServer]:
    web = Path(os.environ["ROOMS_BROWSER_FRONTEND"])
    logs = Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).parent
    env = browser_env()
    origin = f"http://127.0.0.1:{os.environ['E2E_FRONTEND_PORT']}"
    await asyncio.to_thread(
        command, "timeline-web-preflight", ["bun", "run", "preflight"], web, env, logs
    )
    await asyncio.to_thread(
        command, "timeline-web-build", ["bun", "run", "build"], web, env, logs, timeout=900
    )
    serve = [
        "bun",
        "run",
        "next",
        "start",
        "--hostname",
        "127.0.0.1",
        "--port",
        os.environ["E2E_FRONTEND_PORT"],
    ]
    with managed("timeline-web", serve, web, env, logs) as (proc, log):
        await asyncio.to_thread(wait_ready, proc, log, env, url=f"{origin}/login", timeout=150)
        yield BrowserServer(web, env, logs, origin)
