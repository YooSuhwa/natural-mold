"""Run one Rooms timeline scenario against two API replicas of the selected Git revision."""

# ruff: noqa: E402 -- standalone CLI locates the repository's isolated acceptance helpers.
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import tempfile
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import psycopg

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.append(str(ROOT / "scripts/ag_ui_acceptance"))

from ag_ui_acceptance.evidence import collect_failure
from ag_ui_acceptance.native_postgres import native_postgres
from ag_ui_acceptance.openfga import acceptance_openfga
from ag_ui_acceptance.processes import command, ports
from ag_ui_acceptance.stack_sources import digest, revision, stage
from e2e_runner_contract import E2eDsns
from e2e_runner_environment import assert_node22, build_lane_environment

SCENARIOS = (
    "preflight",
    "history",
    "work_items",
    "untargeted",
    "routing_browser",
    "route_model",
    "company_route",
    "company_collaboration",
    "direct_collaboration",
    "automation",
    "automation_browser",
    "collaboration_browser",
    "single_candidate",
    "routing_builder",
    "peer_builder",
    "peer_delegation",
    "peer_approval",
    "peer_parallel",
    "peer_failure",
    "peer_cancel",
    "peer_retirement",
    "peer_depth",
    "peer_restart",
    "peer_late",
    "handoff",
    "handoff_browser",
    "handoff_chain",
    "handoff_limits",
    "team_lead",
    "peer_parallel_browser",
    "builder_scope",
    "work_browser",
    "agent_history",
    "office_roster",
    "office_appearance",
    "office_live",
    "mentions",
    "activity",
    "work_notices",
    "reads",
    "read_browser",
    "read_tabs",
    "panel_return",
    "panel_revocation",
    "restore_browser",
    "restore_long",
    "cohort",
    "browser",
    "faults",
    "performance",
    "performance-control",
    "performance-hot",
    "performance-tabs",
    "performance-smoke",
    "policy",
)


def _check_removed(path: Path, receipt: dict[str, Any], field: str) -> None:
    receipt[field] = not path.exists()
    if not receipt[field]:
        raise RuntimeError(f"Owned timeline fixture survived shutdown ({field})")


def provision(
    repo: Path,
    root: Path,
    output: Path,
    case: str,
    policy: str,
    receipt: dict[str, Any],
) -> None:
    backend = repo / "backend"
    probes = repo / "scripts/rooms_verify"
    logs = root / "services"
    logs.mkdir(mode=0o700)
    readings = logs / "observations"
    readings.mkdir(mode=0o700)
    with ExitStack() as cleanup, ExitStack() as stack:
        cleanup.push(partial(collect_failure, logs, receipt))
        measure_sql = case.startswith("performance")
        pg = stack.enter_context(
            native_postgres(initdb_timeout=180, preload_statement_stats=measure_sql)
        )
        cleanup.callback(_check_removed, pg.data_dir, receipt, "temporary_cluster_removed")
        if measure_sql:
            with psycopg.connect(pg.admin_database_url) as db:
                db.execute("CREATE EXTENSION pg_stat_statements")
        fga = stack.enter_context(acceptance_openfga(backend))
        port_a, port_b, web_port = ports(3)
        url_a, url_b, web = (f"http://127.0.0.1:{port}" for port in (port_a, port_b, web_port))
        dsns = E2eDsns(pg.database_url, pg.database_url_sync, pg.database_url)
        env = build_lane_environment("scripted", "scripted-full", dsns, root)
        env.update(
            **{k: v for k, v in fga.items() if k.startswith("OPENFGA_")},
            AUTHZ_MODE="enforce",
            AUTHZ_ENFORCE_TYPES="organization,agent,room",
            AUTHZ_OUTBOX_POLL_SECONDS="1",
            DEPLOYMENT_MODE="multi_tenant",
            REGISTRATION_POLICY="personal_tenant",
            ALLOW_FIRST_USER_AS_ADMIN="false",
            DB_RLS_ENABLED="true",
            CHAT_RUN_EXECUTION="worker",
            CHAT_RUN_WORKER_CONCURRENCY="4",
            JOBS_POLL_SECONDS="0.4",
            CONVERSATION_GATE_WEB_ENABLED="true",
            CONVERSATION_GATE_ROOM_TEXT_ENABLED="true",
            E2E_BACKEND_PORT=str(port_a),
            E2E_FRONTEND_PORT=str(web_port),
            CORS_ALLOWED_ORIGINS=web,
            NEXT_PUBLIC_API_BASE_URL=url_a,
            DATA_ROOT=str(logs / "data"),
            USER_AVATAR_DIR=str(logs / "data/users"),
            AGENT_IMAGE_DIR=str(logs / "data/agents"),
            MOLDY_BACKEND_SOURCE_ROOT=str(backend),
            SKILL_NODE_MODULES_DIR=str(backend / "skill-node/node_modules"),
            PYTHONPATH=os.pathsep.join([str(probes), str(backend), str(repo / "scripts")]),
            PYTHONDONTWRITEBYTECODE="1",
            ROOMS_API_BASE=url_a,
            ROOMS_SECOND_API_BASE=url_b,
            ROOMS_WORK_OBSERVATIONS=str(readings),
            ROOMS_BROWSER_FRONTEND=str(root / "frontend"),
        )
        if case.startswith("office_"):
            gateway_port, *secondary_ports = ports(2 if case == "office_live" else 1)
            gateway = f"http://127.0.0.1:{gateway_port}"
            env.update(
                ROOMS_OFFICE_PORT=str(gateway_port),
                NEXT_PUBLIC_API_BASE_URL=gateway,
                CORS_ALLOWED_ORIGINS=gateway,
            )
            if case == "office_live":
                (stopped_port,) = secondary_ports
                env.update(
                    ROOMS_OFFICE_STOPPED_PORT=str(stopped_port),
                    NEXT_PUBLIC_API_BASE_URL="/",
                    CORS_ALLOWED_ORIGINS=f"{gateway},http://127.0.0.1:{stopped_port}",
                )
        migration = {**env, "MIGRATION_DATABASE_URL": pg.migration_database_url}
        if measure_sql:
            env["ROOMS_TEST_PG_PID"] = (pg.data_dir / "postmaster.pid").read_text().splitlines()[0]
        if case in {"performance-hot", "performance-tabs"}:
            env["ROOMS_TEST_CHAT_ADMISSION_TIMINGS"] = "1"
        if case == "faults":
            env["ROOMS_TIMELINE_FAULTS"] = "true"
            if checks := receipt.get("selected_fault_checks"):
                env["ROOMS_VERIFY_FAULT_CHECKS"] = ",".join(checks)
        if case == "policy" and "ROOMS_S14_MODEL_DIR" in os.environ:
            env["ROOMS_S14_MODEL_DIR"] = os.environ["ROOMS_S14_MODEL_DIR"]
        command(
            "migration",
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            backend,
            migration,
            logs,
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
            migration,
            logs,
        )
        pg.assert_application_access()
        receipt["rls_application_role_checked"] = True
        if case in {"company_route", "company_collaboration"}:
            from e2e_runner_proxy import (
                read_proxy_receipt,
                start_live_proxy_at,
                stop_live_proxy,
            )

            proxy = start_live_proxy_at(logs, dict(os.environ))

            def finish_live() -> None:
                result = read_proxy_receipt(proxy, stop_live_proxy(proxy))
                receipt["live_egress"] = result
                if not result.get("clean_stop"):
                    raise RuntimeError("Owned live model proxy did not stop cleanly")

            cleanup.callback(finish_live)
            env.update(
                ROOMS_EVAL_PROXY_URL=proxy.base_url,
                ROOMS_EVAL_PROXY_TOKEN=proxy.token,
                ROOMS_EVAL_MODEL=os.environ["E2E_LLM_MODEL"],
            )
        result_path = output / "scenario.json"
        try:
            command(
                "timeline",
                [
                    sys.executable,
                    str(probes / "timeline_suite.py"),
                    str(output),
                    case,
                    policy,
                ],
                backend,
                {**env, "ROOMS_FIXTURE_ADMIN_URL": pg.admin_database_url},
                logs,
                timeout=7200 if measure_sql or case in {"restore_long", "office_live"} else 1800,
            )
        finally:
            if result_path.exists():
                receipt["scenario_result"] = json.loads(result_path.read_bytes())
        if receipt.get("scenario_result", {}).get("status") != "passed":
            raise RuntimeError(f"{case} produced no passing receipt")


def run(args: argparse.Namespace) -> None:
    sha = revision(ROOT, args.revision)
    out = args.output.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    receipt: dict[str, Any] = {
        "source_commit": sha,
        "scenario": args.scenario,
        "policy": args.policy,
        "api_replicas": 2,
        "openfga": "1.22.0",
        "postgres": 16,
        "probe_source": "working" if args.working_probes else "commit",
        "started": datetime.now(UTC).isoformat(),
        "status": "failed",
    }
    if checks := getattr(args, "fault_check", None):
        if args.scenario != "faults":
            raise ValueError("--fault-check requires --scenario faults")
        receipt["selected_fault_checks"] = checks
    try:
        assert_node22()
        with ExitStack() as cleanup:
            source = tempfile.TemporaryDirectory(prefix=".moldy-test-run.rooms-timeline-")
            root = Path(source.name).resolve()
            cleanup.callback(_check_removed, root, receipt, "temporary_tree_removed")
            cleanup.enter_context(source)
            repo = stage(
                ROOT,
                sha,
                ROOT,
                root,
                ROOT,
                False,
                require_protocol=args.scenario not in ("preflight", "cohort"),
                backend_only=args.scenario in ("preflight", "cohort"),
            )
            probes = repo / "scripts/rooms_verify"
            if args.working_probes:
                for pattern in ("timeline_*.py", "timeline_*.mjs", "office_*.mjs"):
                    for source in HERE.glob(pattern):
                        shutil.copy2(source, probes / source.name)
            receipt["probes_sha256"] = {
                path.name: digest(path)
                for path in sorted(probes.iterdir())
                if path.suffix in (".py", ".mjs")
            }
            receipt["provisioner_sha256"] = {
                name: digest(ROOT / name)
                for name in (
                    "scripts/rooms_verify/timeline_gate.py",
                    "scripts/ag_ui_acceptance/native_postgres.py",
                    "scripts/ag_ui_acceptance/openfga.py",
                    "scripts/ag_ui_acceptance/stack_sources.py",
                )
            }
            receipt["dependencies"] = json.loads((root / "source-dependencies.json").read_bytes())
            provision(repo, root, out, args.scenario, args.policy, receipt)
        if receipt.get("selected_fault_checks"):
            receipt["status"] = "selected_fault_checks_passed"
        else:
            receipt["status"] = "working_probe_passed" if args.working_probes else "passed"
    finally:
        receipt["finished"] = datetime.now(UTC).isoformat()
        (out / "timeline.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"{receipt['status']}: {out / 'timeline.json'}", flush=True)


if __name__ == "__main__":

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--policy", choices=("off", "enforce"), default="off")
    parser.add_argument(
        "--fault-check",
        action="append",
        help="Run only this named faults check and mark the receipt as a partial diagnostic",
    )
    parser.add_argument(
        "--working-probes",
        action="store_true",
        help="Copy local probes only, recording their digests as a development run",
    )
    args = parser.parse_args()
    if args.scenario == "policy" and args.policy != "enforce":
        parser.error("The S14 policy scenario requires --policy enforce")
    run(args)
