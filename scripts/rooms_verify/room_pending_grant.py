"""Verify delayed membership grants on a single real FastAPI, PostgreSQL and OpenFGA stack."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this test.
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ag_ui_acceptance.native_postgres import native_postgres
from ag_ui_acceptance.openfga import acceptance_openfga
from ag_ui_acceptance.processes import command, ports
from ag_ui_acceptance.stack_sources import digest, revision, stage
from e2e_runner_contract import E2eDsns
from e2e_runner_environment import assert_node22, build_lane_environment
from management_gate import api_server, stage_probes
from room_http import checked, list_rooms, login
from room_rls import verify_room_rls

if TYPE_CHECKING:
    from room_fga_write_delay import RoomWriteDelay

ROOT = Path(__file__).resolve().parents[2]


def _projection(
    db: psycopg.Connection, room_id: str, user_id: str, grant_id: str
) -> tuple[str, datetime | None, list[datetime]]:
    row = db.execute(
        """
        SELECT g.state, o.processed_at
        FROM resource_grants AS g JOIN authz_outbox AS o
          ON o.source_table = 'resource_grants' AND o.source_id = g.id
        WHERE g.id = %s AND g.resource_type = 'room' AND g.resource_id = %s
          AND g.principal_type = 'user' AND g.principal_id = %s AND g.relation = 'member'
          AND o.op = 'write' AND o.tuple_key = %s
        """,
        (grant_id, room_id, user_id, f"user:{user_id} member room:{room_id}"),
    ).fetchall()
    assert len(row) == 1, "Expected a committed source grant and its own single outbox write"
    periods = db.execute(
        """
        SELECT joined_at, ended_at, valid_until, confirmed_sources
        FROM room_member_periods WHERE room_id = %s AND user_id = %s
        """,
        (room_id, user_id),
    ).fetchall()
    for _, end, expiry, sources in periods:
        assert end is None
        assert expiry is None
        assert sources == {f"direct:{grant_id}": None}
    return row[0][0], row[0][1], [period[0] for period in periods]


async def verify(
    api: str,
    state: dict[str, Any],
    fga_env: dict[str, str],
    db: psycopg.Connection,
    fault: RoomWriteDelay,
) -> dict[str, Any]:
    from room_matrix import current_fga, make_room

    user = state["member"]["id"]
    request = {"principal": {"type": "user", "id": user}, "level": "member"}
    async with (
        httpx.AsyncClient(base_url=api, timeout=30, trust_env=False) as owner,
        httpx.AsyncClient(base_url=api, timeout=30, trust_env=False) as member,
        httpx.AsyncClient(
            base_url=fga_env["OPENFGA_API_URL"],
            headers={"Authorization": f"Bearer {fga_env['OPENFGA_API_TOKEN']}"},
            timeout=10,
            trust_env=False,
        ) as upstream,
    ):
        await login(owner, state["owner"], state["org_id"])
        await login(member, state["member"], state["org_id"])
        baseline, target = await make_room(owner), await make_room(owner)
        rls = verify_room_rls(os.environ["DATABASE_URL_SYNC"], baseline, state["tenant_id"])
        created = await checked(
            owner,
            "POST",
            f"/api/resources/room/{baseline}/grants",
            201,
            json=request,
        )
        _, projected, periods = _projection(db, baseline, user, created.json()["grant_id"])
        assert created.json()["projection_status"] == "confirmed"
        assert projected is not None
        assert len(periods) == 1
        assert (await checked(member, "GET", f"/api/rooms/{baseline}", 200)).json()[
            "id"
        ] == baseline

        url = f"/api/resources/room/{target}/grants"
        room = f"room:{target}"
        fault.arm(user, target)
        try:
            response = await checked(owner, "POST", url, 202, json=request)
            grant = response.json()
            assert grant["projection_status"] == "pending"
            assert grant["principal"] == request["principal"]
            assert grant["level"] == "member"
            grant_id = grant["grant_id"]
            status_url = f"{url}/{grant_id}/projection"
            version = {"granted_at": grant["granted_at"]}
            pending = await checked(owner, "GET", status_url, 200, params=version)
            assert pending.json() == {"projection_status": "pending", "grant_id": grant_id}
            assert fault.denied_count >= 1, "The wire fault did not intercept the target write"
            assert _projection(db, target, user, grant_id) == ("active", None, [])
            assert not await current_fga(upstream, fga_env, user, room, "can_view")
            await checked(member, "GET", f"/api/rooms/{target}", 404)
            assert {r["id"] for r in await list_rooms(member)} == {baseline}
            assert _projection(db, target, user, grant_id) == ("active", None, [])
            last_absent = db.execute("SELECT clock_timestamp()").fetchone()
            assert last_absent is not None
        finally:
            fault.release()

        started = time.monotonic()
        while time.monotonic() - started < 45:
            source, applied, joined = _projection(db, target, user, grant_id)
            assert source == "active"
            if applied is not None and len(joined) == 1:
                break
            await asyncio.sleep(0.15)
        else:
            raise AssertionError("Scheduler did not project the grant and confirm membership")
        elapsed = time.monotonic() - started
        assert joined[0] >= last_absent[0], "Period must start when authorization is confirmed"
        assert await current_fga(upstream, fga_env, user, room, "can_view")
        confirmed = await checked(owner, "GET", status_url, 200, params=version)
        assert confirmed.json() == {"projection_status": "confirmed", "grant_id": grant_id}
        detail = await checked(member, "GET", f"/api/rooms/{target}", 200)
        assert detail.json()["id"] == target
        assert "can_view" in detail.json()["permissions"]
        assert {r["id"] for r in await list_rooms(member)} == {baseline, target}
        replay = (await checked(owner, "POST", url, 200, json=request)).json()
        assert replay["grant_id"] == grant_id
        assert replay["projection_status"] == "confirmed"
        assert _projection(db, target, user, grant_id) == ("active", applied, joined)
        return {
            "rls": rls,
            "healthy_create_status": created.status_code,
            "delayed_create_status": response.status_code,
            "pending_projection_status": grant["projection_status"],
            "owner_projection_reads": [
                pending.json()["projection_status"],
                confirmed.json()["projection_status"],
            ],
            "denied_target_writes": fault.denied_count,
            "open_periods_while_pending": 0,
            "member_detail_while_pending": 404,
            "scheduler_recovery_seconds": round(elapsed, 3),
            "open_periods_before_first_recovered_read": len(joined),
            "confirmed_source_matches_direct_grant": True,
            "first_recovered_detail_status": detail.status_code,
            "idempotent_replay_status": 200,
        }


async def _new_target(api: str, state: dict[str, Any]) -> str:
    from room_matrix import make_room

    async with httpx.AsyncClient(base_url=api, timeout=30, trust_env=False) as owner:
        await login(owner, state["owner"], state["org_id"])
        return await make_room(owner)


def exercise(receipt: Path, browser_output: Path | None) -> None:
    from room_fga_write_delay import delay_room_write
    from room_fixtures import prepare_fixtures

    env = dict(os.environ)
    backend = Path(env["MOLDY_BACKEND_SOURCE_ROOT"])
    run_dir = Path(env["MOLDY_TEST_RUN_ROOT"])
    api_port = int(env["E2E_BACKEND_PORT"])
    api = f"http://127.0.0.1:{api_port}"
    with delay_room_write(env["OPENFGA_API_URL"], env["OPENFGA_STORE_ID"]) as fault:
        api_env = {**env, "OPENFGA_API_URL": fault.url}
        api_env.pop("ROOMS_FIXTURE_ADMIN_URL")
        with api_server("pending-grant-api", "app.main:app", api_port, backend, api_env, run_dir):
            state = prepare_fixtures(env["ROOMS_FIXTURE_ADMIN_URL"], env, api)
            with psycopg.connect(env["ROOMS_FIXTURE_ADMIN_URL"], autocommit=True) as db:
                result = asyncio.run(verify(api, state, env, db, fault))
            if browser_output is not None:
                from room_pending_browser import run_pending_browser

                room_id = asyncio.run(_new_target(api, state))
                fault.arm(state["member"]["id"], room_id)
                try:
                    result["browser"] = run_pending_browser(
                        backend.parent, run_dir, env, state, room_id, fault, browser_output
                    )
                finally:
                    fault.release()
    receipt.write_text(json.dumps(result, indent=2) + "\n")


def run(ref: str, output: Path, *, browser: bool = False) -> None:
    sha = revision(ROOT, ref)
    browser_dir = output.with_name(f"{output.stem}-browser").resolve()
    if output.exists() or (browser and browser_dir.exists()):
        raise FileExistsError("Provide a new output path for the delayed grant check")
    if browser:
        assert_node22()
    with tempfile.TemporaryDirectory(prefix=".moldy-test-run.rooms-grant-") as temporary:
        root = Path(temporary).resolve()
        repo = stage(
            ROOT, sha, ROOT, root, ROOT, False, require_protocol=False, backend_only=not browser
        )
        checksums = stage_probes(repo)
        probes = repo / "scripts/rooms_verify"
        selected = [
            "room_pending_grant.py",
            "room_fga_write_delay.py",
            "room_fixtures.py",
            "room_http.py",
            "room_matrix.py",
            "room_rls.py",
        ]
        if browser:
            for name in ("pending-browser.mjs", "pending-share.mjs"):
                script = probes / name
                script.write_bytes(Path(__file__).with_name(name).read_bytes())
                checksums[name] = digest(script)
                selected.append(name)
            selected.append("room_pending_browser.py")
        backend = repo / "backend"
        with ExitStack() as stack:
            pg = stack.enter_context(native_postgres())
            fga = stack.enter_context(acceptance_openfga(backend))
            dsns = E2eDsns(pg.database_url, pg.database_url_sync, pg.database_url)
            env = build_lane_environment("scripted", "scripted-full", dsns, root)
            api_port, web_port = ports(2)
            env.update(fga)
            env.update(
                AUTHZ_MODE="enforce",
                AUTHZ_ENFORCE_TYPES="organization,agent,room",
                AUTHZ_OUTBOX_POLL_SECONDS="1",
                DEPLOYMENT_MODE="multi_tenant",
                REGISTRATION_POLICY="personal_tenant",
                DB_RLS_ENABLED="true",
                ALLOW_FIRST_USER_AS_ADMIN="false",
                E2E_BACKEND_PORT=str(api_port),
                E2E_FRONTEND_PORT=str(web_port),
                CORS_ALLOWED_ORIGINS=f"http://127.0.0.1:{web_port}",
                NEXT_PUBLIC_API_BASE_URL=f"http://127.0.0.1:{api_port}",
                MOLDY_BACKEND_SOURCE_ROOT=str(backend),
                SKILL_NODE_MODULES_DIR=str(backend / "skill-node/node_modules"),
                PYTHONPATH=os.pathsep.join((str(probes), str(backend))),
                PYTHONDONTWRITEBYTECODE="1",
            )
            migrate = {**env, "MIGRATION_DATABASE_URL": pg.migration_database_url}
            command(
                "migrate",
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                backend,
                migrate,
                root,
            )
            command(
                "force-rls",
                [sys.executable, "-m", "app.migrations.org_authz_v1.rls_activation", "enable"],
                backend,
                migrate,
                root,
            )
            pg.assert_application_access()
            receipt = root / "pending-grant.json"
            probe_command = [
                sys.executable,
                str(probes / "room_pending_grant.py"),
                "--exercise",
                str(receipt),
            ]
            if browser:
                probe_command.extend(["--browser-output", str(browser_dir)])
            command(
                "pending-grant",
                probe_command,
                backend,
                {**env, "ROOMS_FIXTURE_ADMIN_URL": pg.admin_database_url},
                root,
                timeout=1500 if browser else 150,
            )
            result = json.loads(receipt.read_bytes())
        assert not pg.data_dir.exists()
        result.update(
            source_commit=sha,
            status="passed",
            completed=datetime.now(UTC).isoformat(),
            openfga_image="openfga/openfga:v1.22.0",
            model_sha256=digest(backend / "app/authz/model.json"),
            probe_sha256={key: checksums[key] for key in selected},
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as file:
        json.dump(result, file, indent=2)
        file.write("\n")
    print(f"Passed delayed grant verification at {sha[:12]}. {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--output", type=Path, help="New evidence JSON file")
    parser.add_argument(
        "--browser", action="store_true", help="Also exercise the pending grant in Chromium"
    )
    parser.add_argument("--exercise", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--browser-output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.exercise:
        exercise(args.exercise, args.browser_output)
    elif args.output:
        run(args.revision, args.output, browser=args.browser)
    else:
        parser.error("--output is required")
