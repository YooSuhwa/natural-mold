"""Run the pending-grant browser against production Next.js and release its targeted wire fault."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import TYPE_CHECKING, Any

from ag_ui_acceptance.processes import command, managed, scrub_logs, wait_ready

if TYPE_CHECKING:
    from room_fga_write_delay import RoomWriteDelay


def _release_when_observed(checkpoint: Path, stop: Event, fault: RoomWriteDelay) -> bool:
    while not checkpoint.is_file():
        if stop.wait(0.05):
            return False
    fault.release()
    return True


def run_pending_browser(
    repo: Path,
    root: Path,
    env: dict[str, str],
    state: dict[str, Any],
    room_id: str,
    fault: RoomWriteDelay,
    output: Path,
) -> dict[str, Any]:
    """Run two browser sessions and resume only when the UI observes the pending grant."""
    web = root / "frontend"
    probe = repo / "scripts/rooms_verify/pending-browser.mjs"
    public_keys = (
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "TZ",
        "USER",
        "LOGNAME",
        "MOLDY_TEST_RUN_ROOT",
        "E2E_LANE",
        "E2E_PROJECT",
        "E2E_NEXT_BUILD_DIR",
        "E2E_RESULTS_DIR",
        "E2E_AUTH_STATE_PATH",
        "E2E_FRONTEND_PORT",
        "E2E_BACKEND_PORT",
        "NEXT_PUBLIC_API_BASE_URL",
    )
    web_env = {key: env[key] for key in public_keys if key in env}
    web_env["NEXT_TELEMETRY_DISABLED"] = "1"
    try:
        output.mkdir(parents=True, exist_ok=False)
        with TemporaryDirectory(prefix="pending-browser-", dir=root) as temporary:
            private = Path(temporary)
            checkpoint = private / "pending-seen"
            state_file = private / "session.json"
            app_url = env["CORS_ALLOWED_ORIGINS"]
            payload = {
                "app_url": app_url,
                "api_url": env["NEXT_PUBLIC_API_BASE_URL"],
                "owner": state["owner"],
                "member": state["member"],
                "org_id": state["org_id"],
                "target_room_id": room_id,
                "output_dir": str(output.resolve()),
                "pending_seen_path": str(checkpoint),
            }
            with open(state_file, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
                json.dump(payload, f)
            command("assets", ["pnpm", "run", "prepare:assets"], web, web_env, private)
            command(
                "build",
                ["pnpm", "exec", "next", "build", "--webpack"],
                web,
                web_env,
                private,
                timeout=900,
            )
            serve = [
                "pnpm",
                "exec",
                "next",
                "start",
                "--hostname",
                "127.0.0.1",
                "--port",
                env["E2E_FRONTEND_PORT"],
            ]
            with managed("next", serve, web, web_env, private) as (process, log):
                wait_ready(process, log, web_env, url=app_url + "/login", timeout=180)
                denied_before = fault.denied_count
                stop = Event()
                with ThreadPoolExecutor(max_workers=1) as watcher:
                    observed = watcher.submit(_release_when_observed, checkpoint, stop, fault)
                    try:
                        command(
                            "browser",
                            ["node", str(probe), str(state_file)],
                            web,
                            web_env,
                            private,
                            timeout=300,
                        )
                    except RuntimeError as exc:
                        secrets = {
                            f"{role}_PASSWORD": state[role]["password"]
                            for role in ("owner", "member")
                        }
                        diagnostic = scrub_logs(private / "browser.log", secrets)
                        message = str(exc).splitlines()[0]
                        raise RuntimeError(f"{message}\n{diagnostic}") from None
                    finally:
                        stop.set()
                    if not observed.result():
                        raise AssertionError("Browser exited before observing pending membership")
            report = json.loads((output / "pending-browser.json").read_bytes())
            if report.get("status") != "pass":
                raise AssertionError("Browser did not confirm the delayed grant")
            denied_writes = fault.denied_count - denied_before
            if denied_writes < 1:
                raise AssertionError("No write for the browser's fresh room encountered the fault")
            report["deniedTargetWrites"] = denied_writes
            return report
    finally:
        fault.release()
