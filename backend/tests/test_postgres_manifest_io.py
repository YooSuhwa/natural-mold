"""File-descriptor trust-boundary contracts for PostgreSQL manifests."""

from __future__ import annotations

import json
import os
import secrets
import signal
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import NoReturn
from urllib.parse import quote

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import e2e_runner_cli  # noqa: E402
import postgres_manifest_io  # noqa: E402
import postgres_test_runner  # noqa: E402
from e2e_runner_contract import Lane, Project, SelfTest  # noqa: E402
from postgres_cleanup_checker import ManifestValidationError, load_manifest  # noqa: E402
from postgres_manifest_io import (  # noqa: E402
    ManifestPathError,
    _write_all,
    cleanup_receipt_succeeded,
    close_evidence_directory,
    open_evidence_directory,
    write_manifest,
)
from postgres_runner_contract import (  # noqa: E402
    DsnContractError,
    ensure_evidence_root,
    validate_manifest_destination,
)
from postgres_runner_runtime import ScenarioKind, cleanup_run_root  # noqa: E402


def _cleanup_receipt(
    *, foreign_observed: bool, foreign_preserved: bool | None
) -> dict[str, object]:
    return {
        "cleanup_container_removed": True,
        "owned_label_absent": True,
        "port_mapping_removed": True,
        "process_group_stopped": True,
        "cleanup_run_root_removed": True,
        "foreign_containers_observed": foreign_observed,
        "foreign_containers_preserved": foreign_preserved,
    }


def test_interrupted_receipt_rejects_missing_after_snapshot() -> None:
    scenario = _cleanup_receipt(foreign_observed=True, foreign_preserved=None)

    assert cleanup_receipt_succeeded(scenario) is False


def test_main_writes_checker_eligible_parent_interrupt_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    interrupted = postgres_test_runner._early_interrupt_outcome(
        signal.SIGINT,
        process_id=999999,
        process_identity="d" * 64,
    )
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
    monkeypatch.setattr(postgres_test_runner, "_run_scenario", lambda _kind, **_kw: interrupted)
    monkeypatch.setattr(
        postgres_manifest_io,
        "write_manifest",
        lambda _path, payload, _root: captured.append(payload),
    )
    monkeypatch.setattr(
        sys, "argv", ["postgres_test_runner.py", "all", "--manifest", str(tmp_path / "x.json")]
    )

    exit_code = postgres_test_runner.main()

    assert exit_code == 130
    assert captured[0]["status"] == "interrupted"
    assert captured[0]["scenarios"] == [interrupted]


def test_run_cli_recasts_passed_scenario_when_after_snapshot_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scenario: dict[str, object] = {
        "scenario": "all",
        "status": "passed",
        "child_exit_code": 0,
    }
    scenario.update(_cleanup_receipt(foreign_observed=True, foreign_preserved=None))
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
        sys, "argv", ["postgres_test_runner.py", "all", "--manifest", str(tmp_path / "x.json")]
    )

    def interrupted_scenario(
        kind: ScenarioKind, *, process_id: int, process_identity: str
    ) -> dict[str, object]:
        del kind, process_id, process_identity
        return scenario

    exit_code = postgres_manifest_io.run_cli(
        interrupted_scenario,
        postgres_test_runner._early_interrupt_outcome,
    )

    assert exit_code == 1
    assert captured[0]["status"] == "failed"


def test_manifest_destination_accepts_new_file_beneath_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / ".omo" / "evidence" / "project-restart-consolidated-roadmap"
    evidence.mkdir(parents=True)
    destination = evidence / "result.json"

    result = validate_manifest_destination(destination, evidence)

    assert result == destination
    assert not destination.exists()


def test_manifest_destination_rejects_existing_or_symlink_path(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    occupied = evidence / "occupied.json"
    occupied.write_text("old")
    target = evidence / "target.json"
    target.write_text("target")
    linked = evidence / "linked.json"
    linked.symlink_to(target)

    with pytest.raises(FileExistsError):
        validate_manifest_destination(occupied, evidence)
    with pytest.raises(FileExistsError):
        validate_manifest_destination(linked, evidence)


def test_cleanup_run_root_refuses_symlink_replacement(tmp_path: Path) -> None:
    run_root = tmp_path / "run"
    run_root.mkdir()
    identity = run_root.stat()
    run_root.rmdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    sentinel = foreign / "sentinel"
    sentinel.write_text("preserve")
    run_root.symlink_to(foreign, target_is_directory=True)

    removed = cleanup_run_root(run_root, identity.st_dev, identity.st_ino)

    assert removed is False
    assert run_root.is_symlink()
    assert sentinel.read_text() == "preserve"


def test_two_runs_may_create_the_evidence_root_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = Path.mkdir

    def create_after_another_run(folder: Path, mode: int, exist_ok: bool = False) -> None:
        create(folder)
        create(folder, mode, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", create_after_another_run)
    assert ensure_evidence_root(tmp_path).is_dir()


def test_ensure_evidence_root_rejects_symlink_component(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / ".omo").symlink_to(foreign, target_is_directory=True)

    with pytest.raises(DsnContractError, match="evidence_component"):
        ensure_evidence_root(repository)
    assert list(foreign.iterdir()) == []


def test_write_all_retries_short_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = bytearray()

    def short_write(_descriptor: int, payload: bytes | memoryview) -> int:
        chunk = bytes(payload[:2])
        captured.extend(chunk)
        return len(chunk)

    monkeypatch.setattr("postgres_manifest_io.os.write", short_write)

    _write_all(99, b"abcdef")

    assert bytes(captured) == b"abcdef"


def test_initial_outcome_records_process_identity_before_docker_observation(tmp_path: Path) -> None:
    outcome = postgres_test_runner._initial_outcome(
        "all", "a" * 24, tmp_path, process_id=999999, process_identity="d" * 64
    )

    assert outcome["process_id"] == 999999
    assert outcome["process_identity_sha256"] == "d" * 64
    assert outcome["tmpfs_storage"] is False
    assert outcome["storage_inspected"] is False
    assert outcome["port_mapping_observed"] is False
    assert "container_id" not in outcome
    assert "port" not in outcome
    assert outcome["run_root_created"] is True
    assert outcome["warning_scan_complete"] is False


def test_write_manifest_rejects_replaced_evidence_root(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    trusted = open_evidence_directory(evidence)
    displaced = tmp_path / "displaced"
    evidence.rename(displaced)
    evidence.mkdir()

    try:
        with pytest.raises(ManifestPathError, match="evidence_identity"):
            write_manifest(evidence / "result.json", {"status": "passed"}, trusted)
    finally:
        close_evidence_directory(trusted)

    assert not (evidence / "result.json").exists()
    assert not (displaced / "result.json").exists()


def test_write_manifest_rejects_evidence_root_replaced_during_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    trusted = open_evidence_directory(evidence)
    displaced = tmp_path / "displaced"

    def replace_parent(descriptor: int, payload: bytes) -> None:
        _write_all(descriptor, payload)
        evidence.rename(displaced)
        evidence.mkdir()

    monkeypatch.setattr(postgres_manifest_io, "_write_all", replace_parent)
    try:
        with pytest.raises(ManifestPathError, match="evidence_identity"):
            write_manifest(evidence / "result.json", {"status": "passed"}, trusted)
    finally:
        close_evidence_directory(trusted)

    assert not (evidence / "result.json").exists()
    assert not (displaced / "result.json").exists()


@pytest.mark.parametrize(
    ("module", "lane", "callbacks"), [(postgres_manifest_io, "all", 2), (e2e_runner_cli, "live", 1)]
)
def test_no_run_starts_after_the_evidence_root_was_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: ModuleType, lane: str, callbacks: int
) -> None:
    destination = tmp_path / ".omo/evidence/project-restart-consolidated-roadmap/x.json"
    started: list[object] = []

    def open_then_replace(root: Path) -> postgres_manifest_io.EvidenceDirectory:
        opened = open_evidence_directory(root)
        root.rename(root.with_name("displaced"))
        root.mkdir()
        return opened

    def run(*arguments: object, **_kwargs: object) -> NoReturn:
        started.append(arguments)
        raise AssertionError("the run started")

    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "open_evidence_directory", open_then_replace)
    monkeypatch.setattr(sys, "argv", ["runner", lane, "--manifest", str(destination)])

    with pytest.raises(ManifestPathError, match="evidence_identity"):
        module.run_cli(*[run] * callbacks)

    assert started == []


def test_e2e_cli_prints_why_the_run_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destination = tmp_path / ".omo/evidence/project-restart-consolidated-roadmap/x.json"
    manifest: dict[str, object] = {"status": "failed"}
    counted: list[object] = []
    printed: list[object] = []

    def run(
        lane: Lane, project: Project, arguments: tuple[str, ...], self_test: SelfTest
    ) -> tuple[dict[str, object], int]:
        del lane, project, arguments, self_test
        return manifest, 1

    monkeypatch.setattr(e2e_runner_cli, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(e2e_runner_cli, "print_canceled_reads", counted.append)
    monkeypatch.setattr(e2e_runner_cli, "print_failures", printed.append)
    monkeypatch.setattr(sys, "argv", ["runner", "scripted", "--manifest", str(destination)])

    assert e2e_runner_cli.run_cli(run) == 1

    assert json.loads(destination.read_text()) == manifest
    assert counted == printed == [manifest]


@pytest.mark.parametrize("failure", ["write", "file_fsync", "directory_fsync"])
def test_write_manifest_removes_partial_leaf_after_interruption(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    destination = evidence / "result.json"
    trusted = open_evidence_directory(evidence)
    real_write_all = postgres_manifest_io._write_all
    real_fsync = postgres_manifest_io.os.fsync
    fsync_calls = 0

    def interrupted_write(descriptor: int, payload: bytes) -> None:
        if failure == "write":
            postgres_manifest_io.os.write(descriptor, payload[:2])
            raise postgres_manifest_io.RunnerInterrupted(signal.SIGINT)
        real_write_all(descriptor, payload)

    def interrupted_fsync(descriptor: int) -> None:
        nonlocal fsync_calls
        fsync_calls += 1
        target = 1 if failure == "file_fsync" else 2
        if failure != "write" and fsync_calls == target:
            raise postgres_manifest_io.RunnerInterrupted(signal.SIGINT)
        real_fsync(descriptor)

    monkeypatch.setattr(postgres_manifest_io, "_write_all", interrupted_write)
    monkeypatch.setattr(postgres_manifest_io.os, "fsync", interrupted_fsync)
    try:
        with pytest.raises(postgres_manifest_io.RunnerInterrupted):
            write_manifest(destination, {"status": "passed"}, trusted)
    finally:
        close_evidence_directory(trusted)

    assert not destination.exists()


def test_write_manifest_preserves_attacker_swap_after_parent_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    destination = evidence / "result.json"
    trusted = open_evidence_directory(evidence)
    real_fsync = postgres_manifest_io.os.fsync
    swapped = False

    def swap_after_parent_fsync(descriptor: int) -> None:
        nonlocal swapped
        real_fsync(descriptor)
        if descriptor == trusted.descriptor and not swapped:
            swapped = True
            attacker = evidence / "attacker.json"
            attacker.write_text("attacker-owned", encoding="utf-8")
            attacker.replace(destination)

    monkeypatch.setattr(postgres_manifest_io.os, "fsync", swap_after_parent_fsync)
    try:
        with pytest.raises(ManifestPathError, match="manifest_file"):
            write_manifest(destination, {"status": "passed"}, trusted)
    finally:
        close_evidence_directory(trusted)

    assert destination.read_text(encoding="utf-8") == "attacker-owned"


def test_write_manifest_writes_private_bound_regular_file(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    destination = evidence / "result.json"
    trusted = open_evidence_directory(evidence)
    try:
        write_manifest(destination, {"status": "passed"}, trusted)
    finally:
        close_evidence_directory(trusted)

    metadata = destination.lstat()
    assert destination.read_text(encoding="utf-8") == '{"status":"passed"}\n'
    assert stat.S_ISREG(metadata.st_mode)
    assert metadata.st_uid == os.geteuid()
    assert metadata.st_nlink == 1
    assert not metadata.st_mode & 0o022


@pytest.mark.parametrize(
    "holding",
    [
        lambda secret: {"selected_node_ids": [f"tests/test_x.py::test_x[{secret}]"]},
        lambda secret: {"node_elapsed_ns": {f"tests/test_x.py::test_x[{secret}]": 80}},
        lambda secret: {"failure_reason": secret},
    ],
    ids=["name", "duration", "reason"],
)
def test_write_manifest_refuses_a_value_generated_for_this_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    holding: Callable[[str], dict[str, object]],
) -> None:
    secret = secrets.token_urlsafe(24)
    assert quote(secret, safe="") == json.dumps(secret)[1:-1] == secret
    monkeypatch.setattr(postgres_manifest_io, "_RUN_SECRETS", set())
    postgres_manifest_io.keep_out_of_manifest(secret)
    trusted = open_evidence_directory(tmp_path)
    try:
        with pytest.raises(RuntimeError) as caught:
            write_manifest(tmp_path / "result.json", holding(secret), trusted)
        write_manifest(tmp_path / "other.json", holding("another value"), trusted)
    finally:
        close_evidence_directory(trusted)

    assert str(caught.value) == "secret_material: exact_secret in result.json"
    assert [path.name for path in tmp_path.iterdir()] == ["other.json"]


def test_load_manifest_reads_once_from_nofollow_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1}))

    def forbidden_path_probe(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("path_reopened")

    monkeypatch.setattr(Path, "is_file", forbidden_path_probe)
    monkeypatch.setattr(Path, "is_symlink", forbidden_path_probe)
    monkeypatch.setattr(Path, "read_text", forbidden_path_probe)

    loaded = load_manifest(manifest)

    assert loaded == {"schema_version": 1}


def test_load_manifest_rejects_symlink_leaf(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}")
    linked = tmp_path / "linked.json"
    linked.symlink_to(target)

    with pytest.raises(ManifestValidationError, match="manifest_file"):
        load_manifest(linked)
