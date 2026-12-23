"""Canonical disposable PostgreSQL integration-test lifecycle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from contextlib import suppress
from pathlib import Path
from typing import NoReturn, cast

import psycopg
from ci_failure_output import announce, hide_credentials
from postgres_failure_diagnostics import build_child_failure_diagnostics, print_failed_output
from postgres_manifest_io import (
    RunnerInterrupted,
    cleanup_receipt_succeeded,
    defer_cleanup_signals,
    keep_out_of_manifest,
    run_cli,
)
from postgres_progress_receipt import (
    PostgresTestReceipt,
    ProgressReceiptError,
    load_progress_receipt,
)
from postgres_runner_cleanup import CleanupContext, cleanup_scenario_resources
from postgres_runner_contract import (
    build_lane_dsns,
    ensure_evidence_root,
    parse_lane_dsns,
)
from postgres_runner_runtime import (
    REPO_ROOT,
    ExternalScenarioKind,
    OwnedContainer,
    RunnerError,
    ScenarioKind,
    alembic_migration_roundtrip,
    alembic_state,
    build_docker_env,
    build_docker_run_argv,
    choose_tests,
    docker_ids,
    ensure_image,
    inspect_identity,
    inspect_storage,
    lane_env,
    mapped_port,
    run_command,
    run_test_child,
    start_process_scope,
    wait_ready,
)
from postgres_task7_receipt import Task7ReceiptError
from postgres_task7_receipt import (
    capture_task7_history_receipt as _capture_task7_history_receipt,
)
from psycopg import sql


def _initial_outcome(
    kind: str,
    run_id: str,
    run_root: Path | None,
    *,
    process_id: int,
    process_identity: str,
) -> dict[str, object]:
    outcome: dict[str, object] = {
        "scenario": kind,
        "status": "failed",
        "failure_reason": "not_started",
        "child_exit_code": 70,
        "image": "postgres:16-alpine",
        "run_id": run_id,
        "run_root_created": run_root is not None,
        "process_id": process_id,
        "process_identity_sha256": process_identity,
        "tmpfs_storage": False,
        "storage_inspected": False,
        "port_mapping_observed": False,
        "test_receipt": None,
        "warning_hits": [],
        "warning_scan_complete": False,
    }
    if run_root is not None:
        outcome["run_root"] = str(run_root)
    return outcome


def _record_timings(outcome: dict[str, object], path: Path, password: str) -> None:
    """Keep the pauses that can outlast a short time limit inside a test."""
    timings = json.loads(path.read_text())
    outcome.update(timings)
    print(f"tests collected in {timings['collection_ms'] / 1000:.1f} s")
    for kind in ("gc", "event_loop"):
        pauses = [pause for pause in timings["pauses"] if pause["kind"] == kind]
        inside = [pause["ms"] for pause in pauses if pause["phase"] == "call"]
        print(
            f"{kind} pauses over 200 ms: {len(pauses)}, "
            f"inside a test: {len(inside)}, longest {max(inside, default=0)} ms"
        )
    in_tests = [pause for pause in timings["pauses"] if pause["phase"] == "call"]
    for pause in sorted(in_tests, key=lambda pause: pause["ms"], reverse=True)[:5]:
        test = hide_credentials(pause["test"], password)
        print(f"{pause['kind']} pause of {pause['ms']} ms in {test}")


def _show_memory_left(path: Path) -> None:
    """Name the test files that leave the most memory in use."""
    for file, blocks in Counter(json.loads(path.read_text())).most_common(5):
        print(f"memory blocks left in use by {file}: {blocks}")


def _show_quarantined(path: Path, password: str) -> None:
    """Show how the tests ended whose failures do not count for a while."""
    for outcome in json.loads(path.read_text())["outcomes"]:
        print(hide_credentials(outcome, password))


def _running_test(receipt: PostgresTestReceipt) -> str:
    progress = receipt["progress"]
    return f"{progress['active_node_id']} ({progress['active_phase']})"


def _run_scenario(
    kind: ScenarioKind, *targets: str, process_id: int, process_identity: str
) -> dict[str, object]:
    start_process_scope()
    owner_token = secrets.token_hex(32)
    run_id = secrets.token_hex(12)
    owner = OwnedContainer(owner_token, run_id, f"moldy-pg-{run_id}")
    run_root: Path | None = None
    root_stat: os.stat_result | None = None
    receipt: Path | None = None
    before: set[str] | None = None
    outcome = _initial_outcome(
        kind, run_id, None, process_id=process_id, process_identity=process_identity
    )
    password = secrets.token_urlsafe(24)
    keep_out_of_manifest(password)
    detail = ""
    started = time.monotonic()
    try:
        run_root = Path(tempfile.mkdtemp(prefix=".moldy-test-run.pg-"))
        run_root.chmod(stat.S_IRWXU)
        root_stat = run_root.stat()
        receipt = run_root / "pytest-receipt.json"
        outcome.update(
            {
                "run_root": str(run_root),
                "run_root_created": True,
                "run_root_device": root_stat.st_dev,
                "run_root_inode": root_stat.st_ino,
            }
        )
        before = docker_ids()
        ensure_image()
        docker_env = build_docker_env(password)
        created = run_command(
            build_docker_run_argv(owner, disk="2g", server_options=("-c", "max_connections=300")),
            env=docker_env,
            timeout=60,
        )
        if created.returncode != 0:
            raise RunnerError("container_create_failed", created.stderr)
        container_id = created.stdout.strip()
        outcome.update(
            {
                "container_id": container_id,
                "container_id_sha256": hashlib.sha256(container_id.encode()).hexdigest(),
            }
        )
        owner.container_id = container_id
        if inspect_identity(owner.container_id) != (owner.container_id, owner_token):
            raise RunnerError("container_identity_mismatch")
        tmpfs_owned, port_mapped = inspect_storage(owner.container_id, owner_token)
        outcome.update({"tmpfs_storage": tmpfs_owned, "storage_inspected": True})
        if not tmpfs_owned or not port_mapped:
            raise RunnerError("container_storage_or_port_mismatch")
        owner.port = mapped_port(owner.container_id)
        outcome.update({"port": owner.port, "port_mapping_observed": True})
        database = f"moldy_pg_lane_{run_id}"
        admin = build_lane_dsns(
            user="runner",
            password=password,
            port=owner.port,
            database="moldy_pg_lane_admin",
        )
        admin_url = admin.sync_url.replace("moldy_pg_lane_admin", "postgres")
        server = wait_ready(owner.container_id, admin_url)
        dsns = build_lane_dsns(user="runner", password=password, port=owner.port, database=database)
        parse_lane_dsns(dsns)
        with psycopg.connect(admin_url, autocommit=True) as connection:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        env = lane_env(dsns, run_root, receipt)
        prepared = time.monotonic()
        print(f"database ready in {prepared - started:.1f} s")
        head, current, fingerprint, idempotent = alembic_state(env)
        migrated = time.monotonic()
        print(f"migrations checked in {migrated - prepared:.1f} s")
        if kind == "migration-roundtrip":
            migration_roundtrip = alembic_migration_roundtrip(env, head, fingerprint)
            exit_code, output = (0 if migration_roundtrip else 1), ""
        else:
            migration_roundtrip = None
            try:
                exit_code, output = run_test_child(env, kind, *targets)
            except subprocess.TimeoutExpired as timeout:
                partial = "\n".join(
                    part.decode(errors="replace") if isinstance(part, bytes) else part
                    for part in (timeout.stdout, timeout.stderr)
                    if part
                )
                outcome["child_failure_diagnostics"] = build_child_failure_diagnostics(
                    partial.replace(password, "[redacted]")
                )
                print_failed_output(partial, password)
                try:
                    progress_receipt = load_progress_receipt(receipt, require_finished=False)
                    failure_reason = "child_timeout"
                    detail = _running_test(progress_receipt)
                except ProgressReceiptError as error:
                    progress_receipt = None
                    failure_reason = f"child_timeout_{error}"
                outcome.update(
                    {
                        "status": "failed",
                        "failure_reason": failure_reason,
                        "child_exit_code": 70,
                        "server_version_num": server,
                        "alembic_head": head,
                        "alembic_current": current,
                        "schema_fingerprint": fingerprint,
                        "second_upgrade_idempotent": idempotent,
                        "test_receipt": progress_receipt,
                        "tmpfs_storage": tmpfs_owned,
                    }
                )
                return outcome
        warnings = sorted(
            set(
                re.findall(
                    r"(?:SAWarning|ResourceWarning|garbage collector|non-checked-in connection)",
                    output,
                    re.IGNORECASE,
                )
            )
        )
        expected = {
            "all": 0,
            "paths": 0,
            "migration-roundtrip": 0,
            "shard-1": 0,
            "shard-2": 0,
            "shard-3": 0,
            "shard-4": 0,
            "stream-resume": 0,
            "run-lifecycle+stream-resume": 0,
            "queue-concurrency": 0,
            "agent-lifecycle": 0,
            "company-administration": 0,
            "success": 0,
            "child_failure": 23,
            "sigint": 130,
        }[kind]
        print(f"tests ended with exit code {exit_code} in {time.monotonic() - migrated:.1f} s")
        if (timings := run_root / "timings.json").is_file():
            _record_timings(outcome, timings, password)
        if (blocks_left := run_root / "blocks-left.json").is_file():
            _show_memory_left(blocks_left)
        if (quarantined := run_root / "quarantined.json").is_file():
            _show_quarantined(quarantined, password)
        if exit_code != expected:
            outcome["child_failure_diagnostics"] = build_child_failure_diagnostics(output)
            detail = print_failed_output(output, password)
            with suppress(ProgressReceiptError):
                progress_receipt = load_progress_receipt(receipt, require_finished=False)
                if progress_receipt["progress"]["state"] == "running":
                    detail = _running_test(progress_receipt)
        task7_history_receipt = (
            _capture_task7_history_receipt(
                run_root,
                receipt,
                child_succeeded=exit_code == expected,
            )
            if kind == "agent-lifecycle"
            else None
        )
        outcome.update(
            {
                "status": "passed" if exit_code == expected else "failed",
                "failure_reason": None if exit_code == expected else "child_exit",
                "child_exit_code": exit_code,
                "server_version_num": server,
                "alembic_head": head,
                "alembic_current": current,
                "schema_fingerprint": fingerprint,
                "second_upgrade_idempotent": idempotent,
                "warning_hits": warnings,
                "warning_scan_complete": True,
                "test_receipt": load_progress_receipt(receipt, require_finished=True)
                if kind
                in {
                    "all",
                    "paths",
                    "shard-1",
                    "shard-2",
                    "shard-3",
                    "shard-4",
                    "stream-resume",
                    "run-lifecycle+stream-resume",
                    "queue-concurrency",
                    "agent-lifecycle",
                    "company-administration",
                }
                else None,
                "tmpfs_storage": tmpfs_owned,
            }
        )
        if kind in {"shard-1", "shard-2", "shard-3", "shard-4"} and exit_code == 0:
            outcome["collection_sha256"] = (run_root / "collection.sha256").read_text().strip()
        if kind == "agent-lifecycle":
            graph_receipt = run_root / "lifecycle-graph-receipt.json"
            if exit_code == expected and not graph_receipt.is_file():
                raise RunnerError("lifecycle_graph_receipt_missing")
            outcome["lifecycle_graph_receipt"] = (
                json.loads(graph_receipt.read_text()) if graph_receipt.is_file() else None
            )
            if task7_history_receipt is not None:
                outcome["conversation_history_receipt"] = task7_history_receipt
        if migration_roundtrip is not None:
            outcome["migration_roundtrip"] = migration_roundtrip
    except RunnerInterrupted as interrupted:
        outcome.update(
            {
                "status": "interrupted",
                "failure_reason": "signal",
                "child_exit_code": 128 + interrupted.signal_number,
            }
        )
    except RunnerError as error:
        outcome.update({"status": "failed", "failure_reason": str(error)})
        print_failed_output(error.output, password)
    except (Task7ReceiptError, ProgressReceiptError) as error:
        outcome.update({"status": "failed", "failure_reason": str(error)})
    except Exception as error:  # noqa: BLE001 - scenario boundary must emit cleanup receipt
        outcome["failure_reason"] = type(error).__name__
        print(hide_credentials(traceback.format_exc(), password))
    finally:
        with defer_cleanup_signals() as deferred_signals:
            captured_id = outcome.get("container_id")
            if owner.container_id is None and isinstance(captured_id, str):
                owner.container_id = captured_id
            outcome.update(
                cleanup_scenario_resources(
                    CleanupContext(
                        owner=owner,
                        owner_token=owner_token,
                        run_root=run_root,
                        root_device=root_stat.st_dev if root_stat is not None else None,
                        root_inode=root_stat.st_ino if root_stat is not None else None,
                        before_ids=before,
                    )
                )
            )
        if not cleanup_receipt_succeeded(outcome):
            if outcome.get("failure_reason"):
                outcome["failure_before_cleanup"] = outcome["failure_reason"]
                detail = f"after {outcome['failure_reason']} {detail}"
            outcome.update({"status": "failed", "failure_reason": "cleanup_failed"})
        elif deferred_signals:
            strongest = max(deferred_signals)
            outcome.update(
                {
                    "status": "interrupted",
                    "failure_reason": "signal",
                    "child_exit_code": 128 + strongest,
                }
            )
        if outcome["status"] == "failed":
            failure = f"PostgreSQL {kind}: {outcome['failure_reason']} {detail}".rstrip()
            failure = hide_credentials(failure, password)
            print(failure)
            announce(failure)
    return outcome


def _early_interrupt_outcome(
    signal_number: int,
    *,
    process_id: int,
    process_identity: str,
    mode: ExternalScenarioKind = "all",
) -> dict[str, object]:
    """Emit only cleanup facts knowable before resource acquisition."""
    outcome = _initial_outcome(
        mode,
        secrets.token_hex(12),
        None,
        process_id=process_id,
        process_identity=process_identity,
    )
    outcome.update(
        {
            "status": "interrupted",
            "failure_reason": "signal",
            "child_exit_code": 128 + signal_number,
            "cleanup_container_removed": True,
            "owned_label_absent": True,
            "port_mapping_removed": True,
            "process_group_stopped": True,
            "cleanup_run_root_removed": True,
            "foreign_containers_observed": False,
            "foreign_containers_preserved": None,
        }
    )
    return outcome


def _check_like_ci(manifest: Path) -> NoReturn:
    """Become the checker, because it refuses a manifest whose runner is still alive."""
    sys.stdout.flush()
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    checker = str(REPO_ROOT / "scripts/check-isolation-cleanup.py")
    os.execv(sys.executable, [sys.executable, checker, str(manifest)])


def _run_chosen_tests(arguments: list[str]) -> int:
    """Run the tests that a person names, for the one who fixes a failure of CI."""
    parser = argparse.ArgumentParser(prog="run-isolated-postgres-tests.sh paths")
    parser.add_argument("tests", nargs="+")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args(arguments)
    name = f"paths-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.json"
    manifest = REPO_ROOT / (args.manifest or ensure_evidence_root(REPO_ROOT) / name)
    outcome: dict[str, object] = {}

    def run_chosen(
        kind: ScenarioKind, *, process_id: int, process_identity: str
    ) -> dict[str, object]:
        targets = choose_tests(args.tests)
        outcome.update(
            _run_scenario(kind, *targets, process_id=process_id, process_identity=process_identity)
        )
        return outcome

    exit_code = run_cli(
        run_chosen, _early_interrupt_outcome, ["paths", "--manifest", str(manifest)]
    )
    if receipt := cast(PostgresTestReceipt | None, outcome.get("test_receipt")):
        selected = receipt["selected_node_ids"]
        others = {*receipt["failed_node_ids"], *receipt["skipped_node_ids"]}
        passed = set(receipt["executed_node_ids"]) - others
        print(f"테스트 {len(selected)}개 가운데 {len(passed)}개가 통과했습니다.")
    if exit_code == 0:
        _check_like_ci(manifest)
    return exit_code


def main() -> int:
    if sys.argv[1:2] == ["paths"]:
        return _run_chosen_tests(sys.argv[2:])
    return run_cli(_run_scenario, _early_interrupt_outcome)


if __name__ == "__main__":
    raise SystemExit(main())
