"""Manage a private PostgreSQL 16 and API for the Rooms 3-0 reader measurements."""

# Process commands below only use fixed tools and arguments in the new private run.
# ruff: noqa: S603
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
DATABASE = "moldy_e2e_scripted_rooms_baseline"
ARTIFACTS = ROOT / "output/e2e-captures"
DEFAULT_RUN = ARTIFACTS / "20261203-rooms-baseline/stack"
APP_USER = "rooms_baseline_app"
STATE = "private.json"


def write_private(path: Path, payload: Any) -> None:
    with open(path, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(payload, stream, indent=2)
        stream.write("\n")


def free_port() -> int:
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def authenticated_client(state: dict) -> httpx.AsyncClient:
    options = {"base_url": state["api_url"], "timeout": 45.0, "trust_env": False}
    async with httpx.AsyncClient(**options) as login:
        response = await login.post(
            "/api/auth/login", json={"email": state["email"], "password": state["password"]}
        )
        response.raise_for_status()
        return httpx.AsyncClient(
            **options,
            cookies=login.cookies,
            headers={"X-CSRF-Token": response.json()["csrf_token"]},
        )


async def set_policy(state: dict, enabled: bool) -> dict:
    async with await authenticated_client(state) as client:
        endpoint = f"/api/tenants/{state['tenant_id']}/guardrails/conversation-gate"
        current = await client.get(endpoint)
        current.raise_for_status()
        mode = "enforce" if enabled else "off"
        configured = {
            **current.json()["configured"],
            "web_mode": mode,
            "prohibit_original": enabled,
            "on_detection": "redact",
            "required_detector": "common",
        }
        result = await client.put(
            endpoint, json=configured, headers={"If-Match": current.headers["etag"]}
        )
        result.raise_for_status()
        policy = result.json()
        if policy["configured"] != configured or any(
            policy["effective"][path] != mode for path in ("web_ingress", "web_output")
        ):
            raise RuntimeError("Published company gate did not match the requested web policy")
        return policy


async def wait_healthy(state: dict) -> None:
    deadline = time.monotonic() + 150
    async with httpx.AsyncClient(base_url=state["api_url"], timeout=4, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                if (await client.get("/api/health")).is_success:
                    break
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.3)
        else:
            raise RuntimeError("Private API did not start. Check api.log")


async def seed(state: dict) -> None:
    async with await authenticated_client(state) as client:
        orgs = await client.get("/api/me/organizations")
        orgs.raise_for_status()
        org = next(org for org in orgs.json() if org["is_active"])
        state.update(tenant_id=org["tenant_id"], org_id=org["id"])
        users = await client.get("/api/auth/me")
        users.raise_for_status()
        state["user_id"] = users.json()["id"]
        models = await client.get("/api/models")
        models.raise_for_status()
        model = next(row for row in models.json() if row["provider"] == "e2e_scripted")
        agent = await client.post(
            "/api/agents",
            json={
                "name": "Rooms reader baseline",
                "model_id": model["id"],
                "system_prompt": "Respond to the request.",
            },
        )
        agent.raise_for_status()
        state.update(agent_id=agent.json()["id"], model_id=model["id"])
    await set_policy(state, False)


def run_logged(argv: list, log: Path, *, cwd: Path | None = None, env: dict | None = None) -> None:
    with log.open("ab") as out:
        result = subprocess.run(argv, stdout=out, stderr=out, cwd=cwd, env=env, check=False)
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} returned {result.returncode}. Check {log}")


def start_api(run: Path, state: dict, env: dict) -> None:
    target = urlparse(state["api_url"])
    if target.hostname != "127.0.0.1" or not target.port:
        raise ValueError("Private API must use a named loopback port")
    with (run / "api.log").open("ab") as out:
        api = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "instrumented_api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(target.port),
                "--no-access-log",
            ],
            stdout=out,
            stderr=out,
            cwd=run / "data",
            env=env,
            start_new_session=True,
        )
    state["api_pid"] = api.pid
    state["api_identity"] = subprocess.check_output(
        ["/bin/ps", "-p", str(api.pid), "-o", "lstart=,command="], text=True
    ).strip()
    write_private(run / STATE, state)
    asyncio.run(wait_healthy(state))


def stop_api(state: dict) -> None:
    if pid := state.get("api_pid"):
        # A recycled PID cannot match the launch timestamp recorded for this process.
        proc = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "lstart=,command="],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            if proc.stdout.strip() != state["api_identity"]:
                raise ValueError("Refusing to signal a different process")
            os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if subprocess.run(["/bin/ps", "-p", str(pid)], capture_output=True).returncode:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Private API did not stop")


def down(run: Path) -> None:
    state = json.loads((run / STATE).read_text())
    if state["run_dir"] != str(run) or not run.is_relative_to(ARTIFACTS.resolve()):
        raise ValueError("Private state does not belong to this capture directory")
    stop_api(state)
    if (run / "pg/postmaster.pid").is_file():
        run_logged(
            [Path(state["pg_bin"]) / "pg_ctl", "-D", run / "pg", "-m", "fast", "-w", "stop"],
            run / "pg_ctl.log",
        )
    for private in (run / STATE, run / "backend-env.json", run / "init.pw"):
        private.unlink(missing_ok=True)
    shutil.rmtree(run / "pg", ignore_errors=True)
    shutil.rmtree(run / "data", ignore_errors=True)
    shutil.rmtree(run / "source", ignore_errors=True)
    (run / "ready").unlink(missing_ok=True)
    (run / "stopped").touch()


def restart_api(run: Path) -> None:
    state = json.loads((run / STATE).read_text())
    if state["run_dir"] != str(run) or not run.is_relative_to(ARTIFACTS.resolve()):
        raise ValueError("Private state does not belong to this capture directory")
    (run / "ready").unlink()
    stop_api(state)
    # Preserve the complete singleton traces separately from the bounded matrix.
    for name in ("pool.jsonl", "admission.jsonl", "api.log"):
        log = run / name
        if log.exists():
            log.rename(run / (str(state["api_pid"]) + "-" + name))
    env = json.loads(Path(state["backend_env_file"]).read_text())
    start_api(run, state, env)
    state["admission_metrics"] = str(run / "admission.jsonl")
    if not Path(state["admission_metrics"]).is_file():
        raise RuntimeError("Expected bounded reader admission log missing")
    write_private(run / STATE, state)
    (run / "ready").touch()


def up(run: Path, pg_bin: Path, revision: str) -> None:
    if not run.is_relative_to(ARTIFACTS.resolve()):
        raise ValueError("Choose a fresh run directory below output/e2e-captures/")
    run.mkdir(mode=0o700, parents=True)
    (run / "data").mkdir()
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git is required for the baseline source snapshot")
    revision = subprocess.check_output(
        [git, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        cwd=ROOT,
        text=True,
    ).strip()
    archive = subprocess.check_output(
        [git, "archive", revision, "backend/app", "backend/alembic", "backend/alembic.ini"],
        cwd=ROOT,
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
        tree.extractall(run / "source", filter="data")
    source = run / "source/backend"
    init = run / "init.pw"
    owner_password = secrets.token_hex(32)
    app_password = secrets.token_hex(32)
    init.touch(mode=0o600)
    init.write_text(owner_password + "\n")
    pg_port = free_port()
    api_port = free_port()
    while api_port == pg_port:
        api_port = free_port()
    owner = f"postgresql://moldy:{owner_password}@127.0.0.1:{pg_port}/"
    application = f"postgresql://{APP_USER}:{app_password}@127.0.0.1:{pg_port}/{DATABASE}"
    state: dict[str, Any] = {
        "run_dir": str(run),
        "revision": revision,
        "api_url": f"http://127.0.0.1:{api_port}",
        "pg_dsn": owner + DATABASE,
        "app_pg_dsn": application,
        "email": "rooms-baseline@moldy.dev",
        "password": secrets.token_urlsafe(32),
        "pg_bin": str(pg_bin),
        "pool_metrics": str(run / "pool.jsonl"),
        "admission_metrics": str(run / "admission.jsonl"),
        "backend_env_file": str(run / "backend-env.json"),
    }
    write_private(run / STATE, state)
    try:
        run_logged(
            [
                pg_bin / "initdb",
                "-D",
                run / "pg",
                "-U",
                "moldy",
                "-E",
                "UTF8",
                "--locale=C",
                "--auth-host=scram-sha-256",
                "--auth-local=reject",
                f"--pwfile={init}",
            ],
            run / "initdb.log",
        )
        init.unlink()
        opts = (
            f"-p {pg_port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' "
            "-c shared_preload_libraries=pg_stat_statements -c track_commit_timestamp=on"
        )
        run_logged(
            [
                pg_bin / "pg_ctl",
                "-D",
                run / "pg",
                "-l",
                run / "postgres.log",
                "-w",
                "-o",
                opts,
                "start",
            ],
            run / "pg_ctl.log",
        )
        state["pg_pid"] = int((run / "pg/postmaster.pid").read_text().splitlines()[0])
        with psycopg.connect(owner + "postgres", autocommit=True) as db:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(APP_USER), sql.Literal(app_password)
                )
            )
        with psycopg.connect(owner + DATABASE, autocommit=True) as db:
            db.execute("CREATE EXTENSION pg_stat_statements")
        env = {
            key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "LANG") if key in os.environ
        }
        env.update(
            MOLDY_DISABLE_ENV_FILE="true",
            PYTHON_DOTENV_DISABLED="1",
            DATABASE_URL=application.replace("postgresql:", "postgresql+asyncpg:", 1),
            DATABASE_URL_SYNC=application,
            DATA_ROOT=str(run / "data"),
            USER_AVATAR_DIR=str(run / "data/users"),
            AGENT_IMAGE_DIR=str(run / "data/agents"),
            ENCRYPTION_KEYS=secrets.token_hex(32),
            JWT_SECRET=secrets.token_urlsafe(48),
            E2E_SCRIPTED_MODEL_ENABLED="true",
            E2E_SEED_USER_ENABLED="true",
            E2E_USER_EMAIL=state["email"],
            E2E_USER_PASSWORD=state["password"],
            E2E_USER_NAME="Rooms baseline",
            RATE_LIMIT_ENABLED="false",
            SKILL_EVALUATION_ENABLED="false",
            DEPLOYMENT_MODE="multi_tenant",
            REGISTRATION_POLICY="personal_tenant",
            DB_RLS_ENABLED="true",
            CONVERSATION_GATE_WEB_ENABLED="true",
            CHAT_RUN_EXECUTION="api",
            PYTHONPATH=os.pathsep.join([str(Path(__file__).parent.resolve()), str(source)]),
            ROOMS_BASELINE_POOL_METRICS=state["pool_metrics"],
        )
        migration_env = {
            **env,
            "MIGRATION_DATABASE_URL": (owner + DATABASE).replace(
                "postgresql:", "postgresql+asyncpg:", 1
            ),
        }
        run_logged(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            run / "migration.log",
            cwd=source,
            env=migration_env,
        )
        run_logged(
            [sys.executable, "-m", "app.migrations.org_authz_v1.rls_activation", "enable"],
            run / "rls.log",
            cwd=source,
            env=migration_env,
        )
        write_private(run / "backend-env.json", env)
        start_api(run, state, env)
        asyncio.run(seed(state))
        write_private(run / STATE, state)
        (run / "ready").touch()
        (run / "source-revision.txt").write_text(revision + "\n")
        print(f"Private baseline stack ready at {run}", flush=True)
    except BaseException:
        down(run)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "restart-api", "down"))
    parser.add_argument("--revision", default="origin/main")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN)
    parser.add_argument(
        "--pg-bin",
        type=Path,
        default=os.environ.get("VERIFY_PG_BIN", "/opt/homebrew/opt/postgresql@16/bin"),
    )
    args = parser.parse_args()
    if args.action == "up":
        up(args.run_dir.resolve(), args.pg_bin.resolve(), args.revision)
    elif args.action == "restart-api":
        restart_api(args.run_dir.resolve())
    else:
        down(args.run_dir.resolve())
