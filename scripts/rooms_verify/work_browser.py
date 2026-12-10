"""Drive the ordinary approval inbox and bell, then observe the worker's physical resume."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from ag_ui_acceptance.processes import command, managed, wait_ready
from work_approval import _admit, _resumed, _wait

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


def browser_env() -> dict[str, str]:
    public = {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "TZ",
        "USER",
        "LOGNAME",
        "E2E_BACKEND_PORT",
        "E2E_FRONTEND_PORT",
        "E2E_LANE",
        "E2E_PROJECT",
        "E2E_NEXT_BUILD_DIR",
        "MOLDY_TEST_RUN_ROOT",
        "NEXT_PUBLIC_API_BASE_URL",
    }
    return {
        **{key: value for key, value in os.environ.items() if key in public},
        "NEXT_TELEMETRY_DISABLED": "1",
    }


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict:
    web = Path(os.environ["ROOMS_BROWSER_FRONTEND"])
    output = Path(os.environ["ROOMS_BROWSER_OUTPUT"])
    logs = Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).parent
    origin = os.environ["CORS_ALLOWED_ORIGINS"]
    env = browser_env()
    await asyncio.to_thread(output.mkdir, mode=0o700, parents=True, exist_ok=True)
    await asyncio.to_thread(command, "web-preflight", ["bun", "run", "preflight"], web, env, logs)
    await asyncio.to_thread(
        command, "web-build", ["bun", "run", "build"], web, env, logs, timeout=900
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
    with managed("work-web", serve, web, env, logs) as (proc, log):
        await asyncio.to_thread(wait_ready, proc, log, env, url=f"{origin}/login", timeout=150)
        await workers.start()
        message = await _admit(fixture, fixture.agent_a)
        paused = await _wait(fixture, message, fixture.agent_a)
        with tempfile.NamedTemporaryFile(mode="w", dir=logs, prefix="browser-session-") as private:
            json.dump(
                {
                    "app_url": origin,
                    "api_url": fixture.api_base,
                    "org_id": str(fixture.org_id),
                    "room_id": str(fixture.room_id),
                    "assignment_id": str(paused["assignment"]),
                    "approval_id": str(paused["approval"]),
                    "hidden_id": str(paused["conversation_id"]),
                    "hidden_run_id": str(paused["run_id"]),
                    "requester": fixture.identities.accounts["requester"],
                    "manager": fixture.identities.accounts["manager"],
                    "output": str(output),
                },
                private,
            )
            private.flush()
            probe = Path(__file__).with_suffix(".mjs")
            await asyncio.to_thread(
                command,
                "work-browser",
                ["node", str(probe), private.name],
                web,
                env,
                logs,
                timeout=300,
            )
        report = json.loads((output / "s15-browser.json").read_bytes())
        if report.get("status") != "passed":
            raise AssertionError("The browser did not complete its approval decision")
        resumed = await _resumed(fixture, message, paused, "approved")
        if resumed["run_id"] == paused["run_id"]:
            raise AssertionError("The approval did not create a distinct physical resume")
    return {
        "browser": report,
        "decision_via": "requester approval inbox button",
        "physical_resumes": 1,
        "physical_run_completed": True,
    }
