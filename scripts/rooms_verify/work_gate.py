"""Exercise Rooms assignment execution on a pinned API, worker, PostgreSQL and OpenFGA."""

# ruff: noqa: E402 -- the standalone CLI adds the repository's shared acceptance helpers first.
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from ag_ui_acceptance.native_postgres import native_postgres
from ag_ui_acceptance.openfga import acceptance_openfga
from ag_ui_acceptance.processes import command, ports
from ag_ui_acceptance.stack_sources import digest, revision, stage
from e2e_runner_contract import E2eDsns
from e2e_runner_environment import assert_node22, build_lane_environment

SCENARIOS = ("targets", "approval", "runtime", "limits", "omission", "visibility", "browser")


def stage_probes(repo: Path, source_dir: Path = HERE) -> dict[str, str]:
    target = repo / "scripts/rooms_verify"
    target.mkdir(exist_ok=True)
    manifest = {}
    for source in sorted(
        [
            *source_dir.glob("work_*.py"),
            *source_dir.glob("work_*.mjs"),
            *source_dir.glob("file_s17_*.*"),
            *source_dir.glob("timeline_client.py"),
            source_dir / "room_http.py",
            source_dir / "room_fixtures.py",
            source_dir / "room_rls.py",
        ]
    ):
        destination = target / source.name
        if source != destination:
            destination.write_bytes(source.read_bytes())
        manifest[source.name] = digest(destination)
    return manifest


def run_stack(
    repo: Path, root: Path, output: Path, cases: list[str], receipt: dict, *, label: str = ""
) -> None:
    backend = repo / "backend"
    probes = repo / "scripts/rooms_verify"
    private = root / (f"work-gate-{label}" if label else "work-gate")
    private.mkdir(mode=0o700)
    observations = private / "observations"
    observations.mkdir(mode=0o700)
    with ExitStack() as stack:
        pg = stack.enter_context(native_postgres(initdb_timeout=180))
        fga = stack.enter_context(acceptance_openfga(backend))
        api_port, web_port = ports(2)
        api_url = f"http://127.0.0.1:{api_port}"
        dsns = E2eDsns(pg.database_url, pg.database_url_sync, pg.database_url)
        env = build_lane_environment("scripted", "scripted-full", dsns, root)
        env.update(
            **{key: value for key, value in fga.items() if key.startswith("OPENFGA_")},
            AUTHZ_MODE="enforce",
            AUTHZ_ENFORCE_TYPES="organization,agent,room",
            AUTHZ_OUTBOX_POLL_SECONDS="1",
            DEPLOYMENT_MODE="multi_tenant",
            REGISTRATION_POLICY="personal_tenant",
            ALLOW_FIRST_USER_AS_ADMIN="false",
            DB_RLS_ENABLED="true",
            CHAT_RUN_EXECUTION="worker",
            CHAT_RUN_WORKER_CONCURRENCY="4",
            CHAT_RUN_JOB_LEASE_SECONDS="30",
            CHAT_RUN_RECOVERY_STALE_AFTER_SECONDS="15",
            JOBS_POLL_SECONDS="0.4",
            E2E_BACKEND_PORT=str(api_port),
            E2E_FRONTEND_PORT=str(web_port),
            CORS_ALLOWED_ORIGINS=f"http://127.0.0.1:{web_port}",
            NEXT_PUBLIC_API_BASE_URL=api_url,
            DATA_ROOT=str(private / "data"),
            USER_AVATAR_DIR=str(private / "data/users"),
            AGENT_IMAGE_DIR=str(private / "data/agents"),
            MOLDY_BACKEND_SOURCE_ROOT=str(backend),
            SKILL_NODE_MODULES_DIR=str(backend / "skill-node/node_modules"),
            PYTHONPATH=os.pathsep.join([str(probes), str(backend), str(repo / "scripts")]),
            PYTHONDONTWRITEBYTECODE="1",
            ROOMS_API_BASE=api_url,
            ROOMS_WORK_OBSERVATIONS=str(observations),
            ROOMS_BROWSER_FRONTEND=str(root / "frontend"),
            ROOMS_BROWSER_OUTPUT=str(output / "browser"),
        )
        if cases == ["file_s17"]:
            env.update(
                CONVERSATION_GATE_WEB_ENABLED="true",
                CONVERSATION_GATE_ROOM_TEXT_ENABLED="true",
                STORAGE_BACKEND="local",
                STORAGE_LOCAL_ROOT=str(private / "data/objects"),
            )
        migration_env = {**env, "MIGRATION_DATABASE_URL": pg.migration_database_url}
        command(
            "migration",
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            backend,
            migration_env,
            private,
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
            private,
        )
        pg.assert_application_access()
        with psycopg.connect(pg.database_url_sync, connect_timeout=5) as db:
            state = db.execute(
                """SELECT current_setting('server_version_num')::int, current_user,
                          (SELECT version_num FROM alembic_version)"""
            ).fetchone()
        if state is None:
            raise AssertionError("PostgreSQL did not report the application role and migration")
        version, role, migration = state
        receipt["postgres_version"] = version
        receipt["application_role"] = role
        receipt["alembic_head"] = migration
        receipt["rls_application_role_checked"] = True
        checkpoint = output / "scenario-results.json"
        try:
            command(
                "suite",
                [
                    sys.executable,
                    str(probes / "work_suite.py"),
                    str(checkpoint),
                    *cases,
                ],
                backend,
                {**env, "ROOMS_FIXTURE_ADMIN_URL": pg.admin_database_url},
                private,
                timeout=600 + 600 * len(cases),
            )
        finally:
            if checkpoint.is_file():
                receipt.update(json.loads(checkpoint.read_bytes()))
        recorded = receipt.get("scenarios", {})
        incomplete = [case for case in cases if recorded.get(case, {}).get("status") != "passed"]
        if incomplete:
            raise RuntimeError(f"No passing receipt for: {', '.join(incomplete)}")
    if pg.data_dir.exists():
        raise RuntimeError("Temporary PostgreSQL cluster survived shutdown")
    receipt["temporary_postgres_removed"] = True


def run_isolated_cases(
    repo: Path, root: Path, output: Path, cases: list[str], receipt: dict
) -> None:
    # Paused approvals and intentionally interrupted jobs remain durable in their
    # own cluster. They must never run inside another scenario's worker or observer.
    if len(cases) == 1:
        run_stack(repo, root, output, cases, receipt)
        return
    results = receipt["stacks"] = {}
    receipt["scenarios"] = {}
    errors = []
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {}
        for case in cases:
            results[case] = {}
            folder = output / "scenarios" / case
            folder.mkdir(parents=True)
            futures[
                executor.submit(run_stack, repo, root, folder, [case], results[case], label=case)
            ] = case
        for future in as_completed(futures):
            case = futures[future]
            try:
                future.result()
            except Exception as error:
                errors.append(f"{case}: {error}")
            receipt["scenarios"][case] = (
                results[case].pop("scenarios", {}).get(case, {"status": "failed"})
            )
            print(f"{case}: {receipt['scenarios'][case]['status']}", flush=True)
    if errors:
        raise RuntimeError("\n".join(errors))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--output", type=Path, required=True, help="New capture directory")
    parser.add_argument("--scenario", choices=(*SCENARIOS, "preflight", "file_s17"))
    args = parser.parse_args()
    sha = revision(ROOT, args.revision)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    cases: list[str] = [args.scenario] if args.scenario else list(SCENARIOS)
    receipt = {
        "source_commit": sha,
        "requested_scenarios": cases,
        "started": datetime.now(UTC).isoformat(),
        "openfga_image": "openfga/openfga:v1.22.0",
        "authz_mode": "enforce",
        "model_provider": "loopback_openai_compatible"
        if args.scenario == "file_s17"
        else "e2e_scripted",
        "status": "failed",
    }
    helper_paths = (
        "rooms_verify/work_gate.py",
        "ag_ui_acceptance/native_postgres.py",
        "ag_ui_acceptance/openfga.py",
        "ag_ui_acceptance/processes.py",
        "ag_ui_acceptance/stack_sources.py",
        "e2e_runner_contract.py",
        "e2e_runner_environment.py",
    )
    receipt["host_harness_sha256"] = {
        name: digest(ROOT / "scripts" / name) for name in helper_paths
    }
    try:
        browser = "browser" in cases or "file_s17" in cases
        if browser:
            assert_node22()
        with tempfile.TemporaryDirectory(prefix=".moldy-test-run.rooms-work-") as tmp:
            root = Path(tmp).resolve()
            repo = stage(
                ROOT,
                sha,
                ROOT,
                root,
                ROOT,
                False,
                require_protocol=False,
                backend_only=not browser,
            )
            receipt["probes_sha256"] = stage_probes(repo, repo / "scripts/rooms_verify")
            receipt["dependencies"] = json.loads((root / "source-dependencies.json").read_bytes())
            receipt["openfga_model_sha256"] = digest(repo / "backend/app/authz/model.json")
            run_isolated_cases(repo, root, output, cases, receipt)
        if root.exists():
            raise RuntimeError("Temporary source and observation files survived teardown")
        receipt["temporary_tree_removed"] = True
        receipt["status"] = "single_scenario_passed" if args.scenario else "passed"
    finally:
        receipt["finished"] = datetime.now(UTC).isoformat()
        (output / "work.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"{receipt['status']}: {output / 'work.json'}", flush=True)


if __name__ == "__main__":

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    main()
