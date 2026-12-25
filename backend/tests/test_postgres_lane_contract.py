"""What the result file of one PostgreSQL run has to say, and what the runner writes into it."""

from __future__ import annotations

import hashlib
import signal
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import postgres_manifest_io  # noqa: E402
import postgres_test_runner  # noqa: E402
from postgres_cleanup_checker import ManifestValidationError, validate_payload  # noqa: E402
from postgres_runner_runtime import ExternalScenarioKind, ScenarioKind  # noqa: E402


def _scenario(name: str = "shard-1") -> dict[str, object]:
    selected = ["tests/integration/test_example.py::test_commits_are_read_again"]
    receipt = {
        "selected_node_ids": selected,
        "executed_node_ids": selected,
        "deselected_node_ids": [],
        "failed_node_ids": [],
        "skipped_node_ids": [],
        "selected_sha256": hashlib.sha256("\n".join(selected).encode()).hexdigest(),
        "resource_receipt": {
            "database_checked_out": 0,
            "checkpointer_pool_published": False,
            "checkpointer_published": False,
            "conversation_tasks_active": 0,
            "skill_worker_task_active": False,
        },
    }
    return {
        "scenario": name,
        "status": "passed",
        "child_exit_code": 0,
        "image": "postgres:16-alpine",
        "server_version_num": "160010",
        "container_id": "a" * 64,
        "run_id": "b" * 24,
        "container_id_sha256": hashlib.sha256(("a" * 64).encode()).hexdigest(),
        "port": 49152,
        "run_root": "/tmp/.moldy-pg-run-example",
        "run_root_created": True,
        "tmpfs_storage": True,
        "storage_inspected": True,
        "port_mapping_observed": True,
        "run_root_device": 1,
        "run_root_inode": 2,
        "process_id": 999999,
        "process_identity_sha256": "d" * 64,
        "alembic_head": "m63_chat_navigator_indexes",
        "alembic_current": "m63_chat_navigator_indexes",
        "schema_fingerprint": "c" * 64,
        "second_upgrade_idempotent": True,
        "warning_hits": [],
        "warning_scan_complete": True,
        "test_receipt": receipt,
        "cleanup_container_removed": True,
        "owned_label_absent": True,
        "port_mapping_removed": True,
        "process_group_stopped": True,
        "cleanup_run_root_removed": True,
        "foreign_containers_observed": True,
        "foreign_containers_preserved": True,
    }


def _interrupted_scenario() -> dict[str, object]:
    return {
        "scenario": "shard-1",
        "status": "interrupted",
        "failure_reason": "signal",
        "child_exit_code": 130,
        "image": "postgres:16-alpine",
        "run_id": "b" * 24,
        "run_root_created": True,
        "run_root": "/tmp/.moldy-pg-run-interrupt",
        "tmpfs_storage": False,
        "storage_inspected": False,
        "port_mapping_observed": False,
        "process_id": 999999,
        "process_identity_sha256": "d" * 64,
        "warning_hits": [],
        "warning_scan_complete": False,
        "test_receipt": None,
        "cleanup_container_removed": True,
        "owned_label_absent": True,
        "port_mapping_removed": True,
        "process_group_stopped": True,
        "cleanup_run_root_removed": True,
        "foreign_containers_observed": False,
        "foreign_containers_preserved": None,
    }


def _patch_run_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, object]]:
    captured: list[dict[str, object]] = []
    dummy = postgres_manifest_io.EvidenceDirectory(tmp_path, -1, 1, 1)
    monkeypatch.setattr(postgres_manifest_io, "ensure_evidence_root", lambda _repo: tmp_path)
    monkeypatch.setattr(
        postgres_manifest_io, "validate_manifest_destination", lambda path, _root: path
    )
    monkeypatch.setattr(postgres_manifest_io, "open_evidence_directory", lambda _root: dummy)
    monkeypatch.setattr(postgres_manifest_io, "close_evidence_directory", lambda _root: None)
    monkeypatch.setattr(postgres_manifest_io, "verify_evidence_directory", lambda _root: None)
    monkeypatch.setattr(postgres_manifest_io, "process_identity_sha256", lambda: "d" * 64)
    monkeypatch.setattr(
        postgres_manifest_io,
        "write_manifest",
        lambda _path, payload, _root: captured.append(payload),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["postgres_test_runner.py", "shard-1", "--manifest", str(tmp_path / "x.json")],
    )
    return captured


def _payload(
    mode: str, scenario: dict[str, object], *, status: str = "passed"
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "mode": mode,
        "status": status,
        "concurrent_pair": False,
        "scenarios": [scenario],
    }


def test_validate_payload_accepts_a_complete_receipt() -> None:
    validate_payload(_payload("shard-1", _scenario()))


def test_validate_payload_rejects_the_scenario_of_another_lane() -> None:
    payload = _payload("shard-1", _scenario("all"))

    with pytest.raises(ManifestValidationError) as caught:
        validate_payload(payload)
    assert str(caught.value) == "shard_scenarios"


def test_validate_payload_accepts_an_early_interrupt() -> None:
    validate_payload(_payload("shard-1", _interrupted_scenario(), status="interrupted"))


@pytest.mark.parametrize("mode", ["all", "shard-1"])
def test_validate_payload_rejects_passed_receipt_with_nonzero_child_exit(mode: str) -> None:
    scenario = _scenario(mode)
    scenario["child_exit_code"] = 23

    with pytest.raises(ManifestValidationError) as caught:
        validate_payload(_payload(mode, scenario))
    assert str(caught.value) == "child_exit_code"


def test_run_cli_runs_the_named_lane_and_writes_its_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _patch_run_cli(monkeypatch, tmp_path)
    calls: list[ScenarioKind] = []

    def run_scenario(
        kind: ScenarioKind, *, process_id: int, process_identity: str
    ) -> dict[str, object]:
        del process_id, process_identity
        calls.append(kind)
        return _scenario(kind)

    exit_code = postgres_manifest_io.run_cli(
        run_scenario, postgres_test_runner._early_interrupt_outcome
    )

    assert exit_code == 0
    assert calls == ["shard-1"]
    assert captured[0]["mode"] == "shard-1"
    assert captured[0]["scenarios"] == [_scenario()]


def test_run_cli_keeps_the_name_of_the_lane_after_an_early_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _patch_run_cli(monkeypatch, tmp_path)

    def interrupted_runner(
        kind: ScenarioKind, *, process_id: int, process_identity: str
    ) -> dict[str, object]:
        del kind, process_id, process_identity
        raise postgres_manifest_io.RunnerInterrupted(signal.SIGINT)

    def early_interrupt(
        signal_number: int,
        *,
        process_id: int,
        process_identity: str,
        mode: ExternalScenarioKind,
    ) -> dict[str, object]:
        return postgres_test_runner._early_interrupt_outcome(
            signal_number,
            process_id=process_id,
            process_identity=process_identity,
            mode=mode,
        )

    exit_code = postgres_manifest_io.run_cli(interrupted_runner, early_interrupt)

    assert exit_code == 130
    assert captured[0]["mode"] == "shard-1"
    scenarios = captured[0]["scenarios"]
    assert isinstance(scenarios, list)
    scenario = scenarios[0]
    assert isinstance(scenario, dict)
    assert scenario["scenario"] == "shard-1"
