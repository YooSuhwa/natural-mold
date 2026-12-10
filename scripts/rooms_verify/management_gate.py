"""Run the Rooms 3-1 HTTP, RLS and browser checks against an immutable revision."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ag_ui_acceptance.native_postgres import native_postgres
from ag_ui_acceptance.openfga import acceptance_openfga
from ag_ui_acceptance.processes import command, managed, ports, scrub_logs, wait_ready
from ag_ui_acceptance.stack_sources import digest, revision, stage
from e2e_runner_contract import E2eDsns
from e2e_runner_environment import assert_pinned_node, build_lane_environment

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODES = ("legacy", "shadow", "enforce")


def stage_probes(repo: Path) -> dict[str, str]:
    target = repo / "scripts/rooms_verify"
    target.mkdir(exist_ok=True)
    probes = [
        *HERE.glob("room_*.py"),
        *HERE.glob("navigation*.mjs"),
    ]
    manifest = {}
    for source in probes:
        destination = target / source.name
        destination.write_bytes(source.read_bytes())
        manifest[source.name] = digest(destination)
    return manifest


def run_browser(
    probes: Path, root: Path, output: Path, env: dict[str, str], fixture: dict, logs: Path
) -> None:
    web = root / "frontend"
    private_state = root / "browser-state.json"
    with open(private_state, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        json.dump(
            {
                **fixture,
                "app_url": env["CORS_ALLOWED_ORIGINS"],
                "api_url": env["NEXT_PUBLIC_API_BASE_URL"],
                "output_dir": str(output),
            },
            f,
        )
    public_keys = {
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
    }
    web_env = {key: value for key, value in env.items() if key in public_keys}
    web_env["NEXT_TELEMETRY_DISABLED"] = "1"
    try:
        command("assets", ["bun", "run", "prepare:assets"], web, web_env, logs)
        command(
            "build", ["bun", "run", "next", "build", "--webpack"], web, web_env, logs, timeout=900
        )
        with managed(
            "next",
            [
                "bun",
                "run",
                "next",
                "start",
                "--hostname",
                "127.0.0.1",
                "--port",
                env["E2E_FRONTEND_PORT"],
            ],
            web,
            web_env,
            logs,
        ) as (proc, log):
            wait_ready(
                proc,
                log,
                web_env,
                url=env["CORS_ALLOWED_ORIGINS"] + "/login",
                timeout=180,
            )
            command(
                "browser",
                ["node", str(probes / "navigation.mjs"), str(private_state)],
                web,
                web_env,
                logs,
                timeout=900,
            )
    finally:
        private_state.unlink(missing_ok=True)


@contextmanager
def api_server(
    name: str, target: str, port: int, backend: Path, env: dict[str, str], home: Path
) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    command_line = [
        sys.executable,
        "-m",
        "uvicorn",
        target,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    with managed(name, command_line, backend, env, home) as (proc, log):
        wait_ready(proc, log, env, url=f"http://127.0.0.1:{port}/api/health")
        yield proc, log


def verify_mode(mode: str, repo: Path, root: Path, output: Path, receipt: dict) -> None:
    from room_rls import verify_room_rls

    backend = repo / "backend"
    probes = repo / "scripts/rooms_verify"
    home = root / mode
    home.mkdir(mode=0o700)
    with ExitStack() as stack:
        pg = stack.enter_context(native_postgres())
        fga = stack.enter_context(acceptance_openfga(backend))
        api_port, web_port = ports(2)
        api_url = f"http://127.0.0.1:{api_port}"
        app_url = f"http://127.0.0.1:{web_port}"
        dsns = E2eDsns(pg.database_url, pg.database_url_sync, pg.database_url)
        env = build_lane_environment("scripted", "scripted-full", dsns, root)
        env.update(
            **{key: value for key, value in fga.items() if key.startswith("OPENFGA_")},
            AUTHZ_MODE=mode,
            AUTHZ_ENFORCE_TYPES="organization,agent,room",
            AUTHZ_OUTBOX_POLL_SECONDS="1",
            DEPLOYMENT_MODE="multi_tenant",
            REGISTRATION_POLICY="personal_tenant",
            ALLOW_FIRST_USER_AS_ADMIN="false",
            DB_RLS_ENABLED="true",
            CORS_ALLOWED_ORIGINS=app_url,
            E2E_BACKEND_PORT=str(api_port),
            E2E_FRONTEND_PORT=str(web_port),
            NEXT_PUBLIC_API_BASE_URL=api_url,
            DATA_ROOT=str(home / "data"),
            USER_AVATAR_DIR=str(home / "data/users"),
            AGENT_IMAGE_DIR=str(home / "data/agents"),
            MOLDY_BACKEND_SOURCE_ROOT=str(backend),
            SKILL_NODE_MODULES_DIR=str(backend / "skill-node/node_modules"),
            PYTHONPATH=os.pathsep.join([str(probes), str(backend)]),
            PYTHONDONTWRITEBYTECODE="1",
            ROOMS_LIST_METRICS_FILE=str(home / "list-metrics.jsonl"),
        )
        migration_env = {**env, "MIGRATION_DATABASE_URL": pg.migration_database_url}
        command(
            "migration",
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            backend,
            migration_env,
            home,
        )
        command(
            "rls",
            [
                sys.executable,
                "-m",
                "app.migrations.org_authz_v1.rls_activation",
                "enable",
            ],
            backend,
            migration_env,
            home,
        )
        pg.assert_application_access()
        proc, log = stack.enter_context(
            api_server("api", "room_list_budget:app", api_port, backend, env, home)
        )
        print(f"{mode}: FastAPI, PostgreSQL and OpenFGA ready", flush=True)
        checks_path = home / "api-checks.json"
        fixture_path = home / "fixture.json"
        try:
            command(
                "room-matrix",
                [
                    sys.executable,
                    str(probes / "room_matrix.py"),
                    str(checks_path),
                    str(fixture_path),
                ],
                backend,
                {**env, "ROOMS_FIXTURE_ADMIN_URL": pg.admin_database_url},
                home,
                timeout=600,
            )
        except RuntimeError:
            print(scrub_logs(log, env), file=sys.stderr)
            raise
        receipt["api_checks"] = json.loads(checks_path.read_bytes())
        fixture = json.loads(fixture_path.read_bytes())
        receipt["rls"] = verify_room_rls(
            pg.database_url_sync,
            room_id=fixture["rooms"]["a"]["id"],
            tenant_id=fixture["tenant_id"],
        )
        if mode == "enforce":
            from room_budget_check import verify_budget
            from room_emergency_check import verify_emergency

            receipt["list_budget"] = verify_budget(
                api_url, fixture, Path(env["ROOMS_LIST_METRICS_FILE"])
            )
            run_browser(probes, root, output, env, fixture, home)
            browser_report = output / "browser/navigation.json"
            if json.loads(browser_report.read_bytes())["status"] != "pass":
                raise AssertionError("Browser acceptance did not finish every journey")
            receipt["browser_report"] = browser_report.relative_to(output).as_posix()
            (stop_port,) = ports(1)
            stop_env = {**env, "PROJECTS_ROOMS_ENABLED": "false"}
            with api_server("emergency-api", "app.main:app", stop_port, backend, stop_env, home):
                receipt["emergency_stop"] = verify_emergency(
                    f"http://127.0.0.1:{stop_port}", fixture, api_url
                )
    if pg.data_dir.exists() or proc.returncode is None:
        raise RuntimeError("The temporary database or API worker was not released")
    receipt["api_stopped_and_database_removed"] = True
    receipt["status"] = "passed"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--mode", choices=MODES, help="Run just one mode for diagnosis")
    parser.add_argument("--output", type=Path, required=True, help="New capture directory")
    args = parser.parse_args()
    sha = revision(ROOT, args.revision)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    receipt = {
        "source_commit": sha,
        "started": datetime.now(UTC).isoformat(),
        "openfga_image": "openfga/openfga:v1.23.0",
        "modes": {},
        "status": "failed",
    }
    try:
        assert_pinned_node()
        with tempfile.TemporaryDirectory(prefix=".moldy-test-run.rooms-") as temporary:
            root = Path(temporary).resolve()
            repo = stage(ROOT, sha, ROOT, root, ROOT, False, require_protocol=False)
            receipt["probes_sha256"] = stage_probes(repo)
            sys.path.insert(0, str(repo / "scripts/rooms_verify"))
            receipt["model_sha256"] = digest(repo / "backend/app/authz/model.json")
            for mode in [args.mode] if args.mode else MODES:
                result = receipt["modes"][mode] = {"status": "failed"}
                verify_mode(mode, repo, root, output, result)
        if root.exists():
            raise RuntimeError("Temporary web, login or source files survived teardown")
        receipt["temporary_tree_removed"] = True
        receipt["status"] = "passed" if not args.mode else "single_mode_passed"
    finally:
        receipt["finished"] = datetime.now(UTC).isoformat()
        (output / "management.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"{receipt['status']}: {output / 'management.json'}", flush=True)


if __name__ == "__main__":

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    main()
