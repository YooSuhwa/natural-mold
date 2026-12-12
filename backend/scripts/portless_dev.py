"""Run the local Moldy services behind one worktree-specific Portless URL."""

import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from types import FrameType
from typing import Never
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"


def worktree_prefix(root: Path) -> str | None:
    if not (root / ".git").is_file():
        return None
    git = shutil.which("git")
    if git is None:
        sys.exit("Git is required to identify the current worktree.")
    branch = subprocess.run(  # noqa: S603 - fixed Git arguments
        [git, "branch", "--show-current"], cwd=root, capture_output=True, check=True, text=True
    ).stdout.strip()
    if branch:
        return None
    suffix = hashlib.sha256(os.fsencode(root)).hexdigest()[:10]
    return f"wt-{suffix}"


def launch_proxy() -> Never:
    cli = ROOT / "node_modules/.bin/portless"
    if not cli.is_file():
        sys.exit("Run bun install --frozen-lockfile at the repository root first.")
    if "PORTLESS_PREFIX" not in os.environ:
        prefix = worktree_prefix(ROOT)
        if prefix:
            os.environ["PORTLESS_PREFIX"] = prefix
    command = [sys.executable, "-m", "scripts.portless_dev", "--serve"]
    os.execv(cli, [str(cli), "run", "--name", "moldy", *command])  # noqa: S606


def local_ports() -> tuple[int, int]:
    with socket.socket() as web, socket.socket() as api:
        web.bind((HOST, 0))
        api.bind((HOST, 0))
        return web.getsockname()[1], api.getsockname()[1]


def responds(port: int, path: str, timeout: int = 1) -> bool:
    try:
        with closing(HTTPConnection(HOST, port, timeout=timeout)) as connection:
            connection.request("GET", path)
            return connection.getresponse().status == 200
    except (OSError, HTTPException):
        return False


def stop_services(services: dict[str, subprocess.Popen[bytes]]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for process in services.values():
            with suppress(ProcessLookupError):
                os.killpg(process.pid, sig)
        deadline = time.monotonic() + 4
        for process in services.values():
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=max(0, deadline - time.monotonic()))


def serve() -> int:
    origin = os.environ.get("PORTLESS_URL", "")
    url = urlsplit(origin)
    if url.scheme != "https" or not (url.hostname or "").endswith(".localhost"):
        sys.exit("Moldy dev requires a Portless HTTPS proxy with the default .localhost TLD.")
    gateway_port = int(os.environ["PORT"])
    web_port, api_port = local_ports()
    os.environ.update(
        ACCOUNT_PUBLIC_ORIGIN=origin,
        CORS_ALLOWED_ORIGINS=origin,
        COOKIE_DOMAIN="",
        COOKIE_SECURE="true",
        PROJECTS_ROOMS_OFFICE_ENABLED="true",
        NEXT_PUBLIC_API_BASE_URL="/",
        MOLDY_WEB_ORIGIN=f"http://{HOST}:{web_port}",
        MOLDY_API_ORIGIN=f"http://{HOST}:{api_port}",
    )
    from app.conversation_runs.site import RUN_JOBS

    services: dict[str, subprocess.Popen[bytes]] = {}
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    def start(name: str, *args: str, cwd: str = "backend") -> None:
        services[name] = subprocess.Popen(  # noqa: S603 - fixed commands, no shell
            args, cwd=ROOT / cwd, start_new_session=True
        )

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    try:
        python = sys.executable
        start(
            "API",
            python,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            HOST,
            "--port",
            str(api_port),
            "--reload",
            "--reload-dir",
            "app",
        )
        start("run worker", python, "-m", "app.jobs.worker", "--types", ",".join(RUN_JOBS))
        start("worker", python, "-m", "app.jobs.worker")
        start(
            "Next.js",
            "bun",
            "run",
            "dev",
            "--hostname",
            HOST,
            "--port",
            str(web_port),
            cwd="frontend",
        )
        start(
            "Office",
            "bun",
            "run",
            "dev",
            "--host",
            HOST,
            "--port",
            str(gateway_port),
            "--strictPort",
            cwd="office",
        )
        deadline = time.monotonic() + 120
        ready = False
        while not stopping:
            for name, process in services.items():
                code = process.poll()
                if code is not None:
                    print(f"{name} exited ({code}). Stopping Moldy.", file=sys.stderr)
                    return code or 1
            if not ready:
                if time.monotonic() >= deadline:
                    sys.exit("Moldy failed to start within 120s. Check the database and logs.")
                if (
                    responds(api_port, "/api/health")
                    and responds(gateway_port, "/api/health")
                    and responds(gateway_port, "/login", timeout=15)
                ):
                    print(f"Moldy ready: {origin}  |  Office: {origin}/office/", flush=True)
                    ready = True
            time.sleep(0.5)
        return 0
    finally:
        stop_services(services)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        sys.exit(serve())
    if len(sys.argv) != 1:
        sys.exit("Usage: bun run dev (set PORTLESS_PREFIX to override the worktree name)")
    launch_proxy()
