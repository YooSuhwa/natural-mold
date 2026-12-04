"""Inside the staged source, exercise the accepted-message boundary and actual consumers."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import signal
import sys
from pathlib import Path

import httpx
import psycopg
from ag_ui_acceptance.processes import scrub_logs
from fastapi import FastAPI
from work_processes import WorkProcesses

from app.agent_runtime.checkpointer import init_checkpointer, shutdown_checkpointer
from app.authz.runtime import authz_runtime
from app.config import settings


async def preflight(workers: WorkProcesses) -> dict:
    await workers.start()
    async with httpx.AsyncClient(base_url=os.environ["ROOMS_API_BASE"], trust_env=False) as client:
        login = await client.post(
            "/api/auth/login",
            json={
                "email": os.environ["E2E_USER_EMAIL"],
                "password": os.environ["E2E_USER_PASSWORD"],
            },
        )
        login.raise_for_status()
        response = await client.get("/api/models")
        response.raise_for_status()
        scripted = [model for model in response.json() if model["provider"] == "e2e_scripted"]
        if not scripted:
            raise AssertionError("The actual API did not seed the scripted provider")
    with psycopg.connect(settings.database_url_sync) as db:
        state = db.execute(
            """SELECT current_user, current_setting('server_version_num')::int,
            (SELECT version_num FROM alembic_version),
            to_regclass('public.checkpoints') IS NOT NULL"""
        ).fetchone()
    if state is None:
        raise AssertionError("PostgreSQL did not return a preflight result")
    role, version, head, prepared = state
    if version // 10000 != 16 or not prepared:
        raise AssertionError("PostgreSQL 16 or the checkpointer tables are missing")
    return {
        "postgres_version": version,
        "app_role": role,
        "alembic_head": head,
        "postgres_checkpoints": prepared,
        "authenticated_api_scripted_models": len(scripted),
    }


async def suite(path: Path, cases: list[str]) -> None:
    api = os.environ["ROOMS_API_BASE"]
    logs = Path(os.environ["ROOMS_WORK_OBSERVATIONS"]).parent
    backend = Path(os.environ["MOLDY_BACKEND_SOURCE_ROOT"])
    scratch = path.with_suffix(".tmp")
    workers = WorkProcesses(backend, logs, observe=cases != ["preflight"])
    result = {"scenarios": {}, "processes": workers.history}

    def record() -> None:
        scratch.write_text(json.dumps(result, indent=2) + "\n")
        scratch.replace(path)

    try:
        await workers.start_api()
        async with authz_runtime(FastAPI()):
            await init_checkpointer(settings.database_url_sync, min_size=1, max_size=2)
            try:
                for case in cases:
                    print(f"starting {case}", flush=True)
                    result["scenarios"][case] = {"status": "started"}
                    record()
                    if case == "preflight":
                        evidence = await preflight(workers)
                    else:
                        from work_fixtures import build_fixture
                        from work_rls import verify_work_rls

                        fixture = await build_fixture(api, case)
                        probe = importlib.import_module(f"work_{case}")
                        evidence = await probe.verify(fixture, workers)
                        if not isinstance(evidence, dict) or not evidence:
                            raise AssertionError(f"{case} returned an empty receipt")
                        if case == "targets":
                            result["rls"] = verify_work_rls(
                                settings.database_url_sync,
                                fixture.tenant_id,
                                fixture.room_id,
                                requester_id=fixture.requester_id,
                            )
                    await workers.stop()
                    await workers.start_api()
                    result["scenarios"][case] = {**evidence, "status": "passed"}
                    record()
                    print(f"passed {case}", flush=True)
            finally:
                await shutdown_checkpointer()
    except BaseException:
        for log in sorted(logs.glob("*-*.log"))[-3:]:
            print(f"{log.name}\n{scrub_logs(log, dict(os.environ))}", file=sys.stderr)
        raise
    finally:
        try:
            await workers.close()
        finally:
            record()


if __name__ == "__main__":

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    asyncio.run(suite(Path(sys.argv[1]), sys.argv[2:]))
