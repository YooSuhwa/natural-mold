"""Run the local Moldy services behind one worktree-specific Portless URL."""

import errno
import fcntl
import hashlib
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import asdict, dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from types import FrameType
from typing import Never
from urllib.parse import urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
STATE = ROOT / "output" / "portless"
RELOAD_GRACE = 30


@dataclass
class Session:
    run_id: str
    origin: str
    gateway_port: int
    phase: str = "starting"
    ca_file: str | None = None
    launcher_pid: int | None = None

    def publish(self, phase: str) -> None:
        self.phase = phase
        temp = STATE / "session.tmp"
        temp.write_text(json.dumps(asdict(self)))
        temp.replace(STATE / "session.json")

    def stop_requested(self) -> bool:
        try:
            return (STATE / "stop").read_text() == self.run_id
        except FileNotFoundError:
            return False

    def launcher_running(self) -> bool:
        if not self.launcher_pid:
            return False
        try:
            os.kill(self.launcher_pid, 0)
        except ProcessLookupError:
            return False
        return True

    def public_ready(self) -> bool:
        url = urlsplit(self.origin)
        if not url.hostname or not url.hostname.endswith(".localhost"):
            return False
        try:
            context = ssl.create_default_context(cafile=self.ca_file)
            for path in ("/api/health", "/login"):
                with (
                    socket.create_connection((HOST, url.port or 443), timeout=5) as raw,
                    closing(HTTPSConnection(url.hostname, url.port, context=context)) as connection,
                ):
                    connection.sock = context.wrap_socket(raw, server_hostname=url.hostname)
                    connection.request("GET", path)
                    if connection.getresponse().status != 200:
                        return False
            return True
        except (OSError, HTTPException):
            return False


@contextmanager
def worktree_lock() -> Iterator[bool]:
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def current_session() -> Session | None:
    with worktree_lock() as acquired:
        if acquired:
            return None
        try:
            return Session(**json.loads((STATE / "session.json").read_text()))
        except FileNotFoundError:
            return None


def control(*, stop: bool) -> int:
    session = current_session()
    if session is None:
        print(f"Moldy stopped: {ROOT}")
        return 0 if stop else 1
    if not stop:
        phase = session.phase
        if phase == "ready" and not session.public_ready():
            phase = "unhealthy"
        print(f"Moldy {phase}: {session.origin}  |  {ROOT}")
        return 0 if phase == "ready" else 1
    (STATE / "stop").write_text(session.run_id)
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        running = current_session()
        if (running is not None and running.run_id != session.run_id) or (
            running is None and not session.launcher_running()
        ):
            print(f"Moldy stopped: {session.origin}  |  {ROOT}")
            return 0
        time.sleep(0.2)
    sys.exit("Moldy did not stop within 35s. Check the original terminal.")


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
    os.environ["MOLDY_PORTLESS_PID"] = str(os.getpid())
    os.execv(cli, [str(cli), "run", "--name", "moldy", *command])  # noqa: S606


def local_ports(gateway_port: int) -> tuple[int, int]:
    with socket.socket() as gateway, socket.socket() as web, socket.socket() as api:
        gateway.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        gateway.bind((HOST, gateway_port))
        web.bind((HOST, 0))
        api.bind((HOST, 0))
        return web.getsockname()[1], api.getsockname()[1]


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
        except OSError as exc:
            return exc.errno == errno.EADDRINUSE
    return False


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
    session = Session(
        uuid4().hex,
        origin,
        int(os.environ["PORT"]),
        ca_file=os.environ.get("NODE_EXTRA_CA_CERTS"),
        launcher_pid=int(os.environ.pop("MOLDY_PORTLESS_PID", "0")),
    )
    os.environ.update(
        ACCOUNT_PUBLIC_ORIGIN=origin,
        CORS_ALLOWED_ORIGINS=origin,
        COOKIE_DOMAIN="",
        COOKIE_SECURE="true",
        NEXT_PUBLIC_API_BASE_URL="/",
    )
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    def should_stop() -> bool:
        return stopping or session.stop_requested()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    with worktree_lock() as acquired:
        if not acquired:
            sys.exit("Moldy is already running here. Use bun run dev:status.")
        try:
            session.publish("starting")
            for attempt in range(3):
                if should_stop():
                    return 0
                try:
                    return run_stack(session, should_stop)
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE:
                        raise
                    if attempt == 2 or port_in_use(session.gateway_port):
                        sys.exit("Port in use. Run bun run dev again to get new ports.")
                    print("Port in use. Retrying with new local ports.", file=sys.stderr)
            return 1
        finally:
            (STATE / "session.json").unlink(missing_ok=True)
            (STATE / "stop").unlink(missing_ok=True)


def run_stack(session: Session, should_stop: Callable[[], bool]) -> int:
    from app.conversation_runs.site import RUN_JOBS

    gateway_port = session.gateway_port
    web_port, api_port = local_ports(gateway_port)
    os.environ.update(
        MOLDY_WEB_ORIGIN=f"http://{HOST}:{web_port}",
        MOLDY_API_ORIGIN=f"http://{HOST}:{api_port}",
    )
    services: dict[str, subprocess.Popen[bytes]] = {}

    def start(name: str, *args: str, cwd: str = "backend") -> None:
        services[name] = subprocess.Popen(  # noqa: S603 - fixed commands, no shell
            args, cwd=ROOT / cwd, start_new_session=True
        )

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
        return monitor(session, services, web_port, api_port, should_stop)
    finally:
        stop_services(services)


def monitor(
    session: Session,
    services: dict[str, subprocess.Popen[bytes]],
    web_port: int,
    api_port: int,
    should_stop: Callable[[], bool],
) -> int:
    deadline = time.monotonic() + 120
    next_check = 0.0
    ports = {"API": api_port, "Next.js": web_port}
    while not should_stop():
        for name, process in services.items():
            code = process.poll()
            if code is None:
                continue
            if code and session.phase == "starting" and name in ports and port_in_use(ports[name]):
                raise OSError(errno.EADDRINUSE, f"{name} port in use")
            print(f"{name} exited ({code}). Stopping Moldy.", file=sys.stderr)
            return code or 1
        now = time.monotonic()
        if now >= next_check:
            healthy = (
                session.phase != "starting" or responds(api_port, "/api/health")
            ) and responds(session.gateway_port, "/api/health")
            if session.phase == "starting":
                if healthy and responds(session.gateway_port, "/login", timeout=15):
                    session.publish("ready")
                    print(
                        f"Moldy ready: {session.origin}  |  Office: {session.origin}/office/",
                        flush=True,
                    )
                elif now >= deadline:
                    sys.exit("Moldy failed to start within 120s. Check the database and logs.")
            elif not healthy and session.phase == "ready":
                session.publish("unhealthy")
                deadline = now + RELOAD_GRACE
                print(
                    f"API unavailable. Waiting up to {RELOAD_GRACE}s for reload.", file=sys.stderr
                )
            elif session.phase == "unhealthy":
                if healthy:
                    session.publish("ready")
                    print("Moldy API recovered.", flush=True)
                elif now >= deadline:
                    sys.exit("API did not recover. Stopping Moldy.")
            next_check = now + (0.5 if session.phase == "starting" else 3)
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        sys.exit(serve())
    if sys.argv[1:] in (["--status"], ["--stop"]):
        sys.exit(control(stop=sys.argv[1] == "--stop"))
    if len(sys.argv) != 1:
        sys.exit("Usage: bun run dev (set PORTLESS_PREFIX to override the worktree name)")
    if current_session():
        sys.exit(control(stop=False))
    launch_proxy()
