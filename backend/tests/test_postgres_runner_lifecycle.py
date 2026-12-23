"""Behavior contracts for the disposable PostgreSQL runner."""

from __future__ import annotations

import json
import secrets
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from tests.postgres_failure_diagnostics_support import (
    _configure_failed_lifecycle_scenario,
    _test_receipt,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import postgres_manifest_io  # noqa: E402
import postgres_runner_cleanup  # noqa: E402
import postgres_runner_runtime  # noqa: E402
import postgres_test_runner  # noqa: E402
from postgres_manifest_io import on_signal  # noqa: E402
from postgres_runner_contract import (  # noqa: E402
    DsnContractError,
    build_lane_dsns,
    parse_lane_dsns,
)
from postgres_runner_runtime import (  # noqa: E402
    IMAGE,
    OwnedContainer,
    RunnerError,
    ScenarioKind,
    build_docker_env,
    build_docker_run_argv,
    ensure_image,
    lane_env,
    run_test_child,
)
from postgres_test_runner import _run_scenario  # noqa: E402


def test_lane_dsns_round_trip_when_generated_for_loopback() -> None:
    raw = build_lane_dsns(
        user="runner", password="dummy-value", port=49152, database="moldy_pg_lane_a1"
    )

    parsed = parse_lane_dsns(raw)

    assert parsed.host == "127.0.0.1"
    assert parsed.port == 49152
    assert parsed.database == "moldy_pg_lane_a1"


@pytest.mark.parametrize(
    ("field", "replacement", "reason"),
    [
        ("async_url", "postgresql://runner:x@127.0.0.1:49152/moldy_pg_lane_a1", "async_driver"),
        (
            "sync_url",
            "postgresql+asyncpg://runner:x@127.0.0.1:49152/moldy_pg_lane_a1",
            "sync_driver",
        ),
        (
            "integration_url",
            "postgresql://runner:x@127.0.0.1:49152/moldy_pg_lane_a1",
            "integration_driver",
        ),
        (
            "async_url",
            "postgresql+asyncpg://runner:x@localhost:49152/moldy_pg_lane_a1",
            "target_mismatch",
        ),
        ("async_url", "postgresql+asyncpg://runner:x@127.0.0.1:49152/moldy", "unsafe_database"),
        (
            "async_url",
            "postgresql+asyncpg://runner:x@127.0.0.1:49152/moldy_pg_lane_a1?q=1",
            "url_options",
        ),
    ],
)
def test_lane_dsn_rejects_unsafe_or_mismatched_input_without_url(
    field: str,
    replacement: str,
    reason: str,
) -> None:
    raw = build_lane_dsns(user="runner", password="x", port=49152, database="moldy_pg_lane_a1")
    broken = raw._replace(**{field: replacement})

    with pytest.raises(DsnContractError) as caught:
        parse_lane_dsns(broken)

    assert str(caught.value) == reason
    assert "postgresql" not in str(caught.value)


def test_lane_env_does_not_inherit_provider_credentials(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "canary-must-not-cross")
    monkeypatch.setenv("CI", "true")
    dsns = build_lane_dsns(user="runner", password="dummy", port=49152, database="moldy_pg_lane_a1")

    child = lane_env(dsns, tmp_path, tmp_path / "receipt.json")

    assert "OPENAI_API_KEY" not in child
    assert child["CI"] == "true", "pytest cuts failure messages short outside CI"
    assert child["DATABASE_URL"] == dsns.async_url


def test_docker_argv_uses_environment_reference_not_password_value() -> None:
    owner = OwnedContainer("private-owner", "public-run", "owned-name")
    password = "database-password-canary"

    argv = build_docker_run_argv(owner)
    environment = build_docker_env(password)

    assert "POSTGRES_PASSWORD" in argv
    assert all(password not in argument for argument in argv)
    assert not any(argument.startswith("POSTGRES_PASSWORD=") for argument in argv)
    assert environment["POSTGRES_PASSWORD"] == password


def test_docker_env_does_not_inherit_provider_key(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "provider-canary")
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:65535")
    monkeypatch.setenv("DOCKER_CONFIG", "/tmp/attacker-docker-config")
    monkeypatch.setenv("DOCKER_CONTEXT", "attacker-context")

    child = build_docker_env("database-dummy")

    assert child == {"POSTGRES_PASSWORD": "database-dummy"}


def test_runner_selects_all_marked_integration_nodes_not_only_directory(monkeypatch) -> None:
    dsns = build_lane_dsns(user="runner", password="dummy", port=49152, database="moldy_pg_lane_a1")
    environment = {
        "DATABASE_URL": dsns.async_url,
        "DATABASE_URL_SYNC": dsns.sync_url,
        "INTEGRATION_DATABASE_URL": dsns.integration_url,
    }
    commands: list[list[str]] = []

    def record_command(argv: list[str], **_kwargs: object):
        commands.append(argv)
        import subprocess

        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("postgres_runner_runtime.run_command", record_command)

    exit_code, _output = run_test_child(environment, "all")

    assert exit_code == 0
    assert commands[0][-3:] == ["tests", "-m", "integration"]
    assert "tests/integration" not in commands[0]


def test_child_timeout_budgets_cover_full_sharded_and_focused_lanes(monkeypatch) -> None:
    dsns = build_lane_dsns(user="runner", password="dummy", port=49152, database="moldy_pg_lane_a1")
    environment = {
        "DATABASE_URL": dsns.async_url,
        "DATABASE_URL_SYNC": dsns.sync_url,
        "INTEGRATION_DATABASE_URL": dsns.integration_url,
    }
    modes: tuple[ScenarioKind, ...] = tuple(
        mode for mode in get_args(ScenarioKind) if mode != "migration-roundtrip"
    )
    observed: dict[ScenarioKind, int] = {}
    current: ScenarioKind = "all"

    def record_command(
        argv: list[str], *, timeout: int, **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        observed[current] = timeout
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("postgres_runner_runtime.run_command", record_command)

    for current in modes:
        run_test_child(environment, current)

    assert set(observed) == set(modes)
    assert (
        observed["all"]
        == observed["shard-1"]
        == observed["shard-2"]
        == observed["shard-3"]
        == observed["shard-4"]
        == 1800
    )
    assert observed["company-administration"] == 1200
    assert {
        timeout
        for mode, timeout in observed.items()
        if mode not in {"all", "shard-1", "shard-2", "shard-3", "shard-4", "company-administration"}
    } == {600}


def _missing_image(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[list[str]]:
    """Let `docker pull` answer with these errors, one per try; "" means that it succeeds."""
    commands: list[list[str]] = []
    remaining = iter(answers)

    def docker(argv: list[str], *, timeout: float, **_kwargs: object):
        commands.append(argv)
        if argv[1] == "image":
            return subprocess.CompletedProcess(argv, 1, "[]", "No such image")
        assert argv == ["docker", "pull", IMAGE]
        error = next(remaining)
        if error == "too slow":
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 1 if error else 0, "", error)

    monkeypatch.setattr(postgres_runner_runtime, "run_command", docker)
    return commands


def test_local_image_is_used_without_asking_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def docker(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(postgres_runner_runtime, "run_command", docker)

    ensure_image()

    assert commands == [["docker", "image", "inspect", IMAGE]]


@pytest.mark.parametrize("failures", [[], ["registry is down"], ["registry is down", "too slow"]])
def test_missing_image_is_downloaded_in_up_to_three_tries(
    monkeypatch: pytest.MonkeyPatch, failures: list[str]
) -> None:
    commands = _missing_image(monkeypatch, *failures, "")

    ensure_image()

    assert len(commands) == 1 + len(failures) + 1


@pytest.mark.parametrize(
    ("last", "shown"),
    [("registry is down", "registry is down"), ("too slow", "timed out after 120 seconds")],
)
def test_image_download_gives_up_after_three_tries(
    monkeypatch: pytest.MonkeyPatch, last: str, shown: str
) -> None:
    commands = _missing_image(monkeypatch, "too slow", "registry is down", last)

    with pytest.raises(RunnerError, match="^image_pull_failed$") as caught:
        ensure_image()

    assert len(commands) == 1 + 3
    assert shown in caught.value.output


def test_failed_image_download_is_the_reason_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, "unused")
    monkeypatch.setattr(postgres_test_runner, "ensure_image", ensure_image)
    _missing_image(monkeypatch, *["registry is down"] * 3)
    started: list[list[str]] = []
    monkeypatch.setattr(
        postgres_test_runner, "run_command", lambda argv, **_kwargs: started.append(argv)
    )

    outcome = _run_scenario("all", process_id=999999, process_identity="d" * 64)

    assert outcome["failure_reason"] == "image_pull_failed"
    assert started == []
    shown = capsys.readouterr().out.splitlines()
    assert "registry is down" in shown
    assert "PostgreSQL all: image_pull_failed" in shown


def test_runner_neither_shows_nor_writes_the_password_it_generated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    password = secrets.token_urlsafe(24)
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, "unused")
    monkeypatch.setattr(postgres_test_runner.secrets, "token_urlsafe", lambda _size: password)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    destination = evidence / "ci-postgres.json"
    monkeypatch.setattr(postgres_manifest_io, "ensure_evidence_root", lambda _repo: evidence)
    monkeypatch.setattr(sys, "argv", ["runner", "all", "--manifest", str(destination)])

    def slow_child(environment: dict[str, str], _kind: str) -> tuple[int, str]:
        receipt = _test_receipt(state="running", name=f"tests/example.py::test_x[{password}]")
        Path(environment["MOLDY_PG_TEST_RECEIPT"]).write_text(json.dumps(receipt))
        raise subprocess.TimeoutExpired(["pytest"], 1800)

    monkeypatch.setattr(postgres_test_runner, "run_test_child", slow_child)

    with pytest.raises(RuntimeError) as caught:
        postgres_test_runner.main()

    assert str(caught.value) == "secret_material: exact_secret in ci-postgres.json"
    assert not destination.exists()
    shown = capsys.readouterr().out
    assert "PostgreSQL all: child_timeout tests/example.py::test_x[" in shown
    assert password not in shown


def test_parent_signal_after_container_create_emits_progressive_cleanup_receipt(
    monkeypatch,
) -> None:
    container_id = "a" * 64
    captured_owner: list[OwnedContainer] = []
    monkeypatch.setattr(postgres_test_runner, "start_process_scope", lambda: None)
    monkeypatch.setattr(postgres_test_runner, "docker_baseline_ids", lambda: {"foreign"})
    monkeypatch.setattr(postgres_test_runner, "ensure_image", lambda: None)
    monkeypatch.setattr(postgres_runner_cleanup, "process_groups_stopped", lambda: True)
    monkeypatch.setattr(postgres_test_runner, "build_docker_env", lambda _password: {})
    monkeypatch.setattr(
        postgres_test_runner,
        "build_docker_run_argv",
        lambda owner: captured_owner.append(owner) or ["docker", "run"],
    )

    def recorded_command(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        output = "" if argv[1:3] == ["ps", "-aq"] else container_id
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(postgres_test_runner, "run_command", recorded_command)
    monkeypatch.setattr(postgres_runner_cleanup, "run_command", recorded_command)
    monkeypatch.setattr(
        postgres_test_runner,
        "inspect_identity",
        lambda identifier: (identifier, captured_owner[0].owner_token),
    )
    monkeypatch.setattr(postgres_test_runner, "inspect_storage", lambda _id, _token: (True, True))
    monkeypatch.setattr(
        postgres_test_runner, "mapped_port", lambda _id: signal.raise_signal(signal.SIGINT)
    )
    monkeypatch.setattr(postgres_runner_cleanup, "cleanup_container", lambda _owner, **_kw: True)
    monkeypatch.setattr(
        postgres_runner_cleanup, "verify_container_absence", lambda _owner: (True, True, True)
    )
    monkeypatch.setattr(postgres_runner_cleanup, "docker_ids", lambda: {"foreign"})

    def remove_root(path: Path, _device: int, _inode: int) -> bool:
        shutil.rmtree(path)
        return True

    monkeypatch.setattr(postgres_runner_cleanup, "cleanup_run_root", remove_root)
    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, on_signal)
    try:
        outcome = _run_scenario("all", process_id=999999, process_identity="d" * 64)
    finally:
        signal.signal(signal.SIGINT, previous)

    assert outcome["status"] == "interrupted"
    assert outcome["child_exit_code"] == 130
    assert outcome["container_id"] == container_id
    assert (
        outcome["container_id_sha256"]
        == "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb"
    )
    assert outcome["storage_inspected"] is True
    assert outcome["port_mapping_observed"] is False
    assert outcome["warning_scan_complete"] is False
    assert outcome["cleanup_container_removed"] is True
    assert outcome["owned_label_absent"] is True
    assert outcome["port_mapping_removed"] is True
    assert outcome["process_group_stopped"] is True
    assert outcome["cleanup_run_root_removed"] is True
    assert outcome["foreign_containers_preserved"] is True
    assert not Path(str(outcome["run_root"])).exists()


def test_cleanup_failure_overrides_child_success(monkeypatch, tmp_path: Path) -> None:
    def isolated_mkdtemp(*, prefix: str) -> str:
        run_root = tmp_path / f"{prefix}fixture"
        run_root.mkdir()
        return str(run_root)

    monkeypatch.setattr(postgres_test_runner.tempfile, "mkdtemp", isolated_mkdtemp)
    monkeypatch.setattr(postgres_test_runner, "start_process_scope", lambda: None)
    monkeypatch.setattr(
        postgres_test_runner,
        "_initial_outcome",
        lambda *_args, **_kwargs: {
            "scenario": "success",
            "status": "passed",
            "child_exit_code": 0,
        },
    )
    monkeypatch.setattr(postgres_test_runner, "docker_baseline_ids", lambda: {"foreign"})
    monkeypatch.setattr(postgres_test_runner, "ensure_image", lambda: None)
    monkeypatch.setattr(postgres_test_runner, "build_docker_env", lambda _password: {})
    monkeypatch.setattr(
        postgres_test_runner,
        "run_command",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 1, "", ""),
    )
    monkeypatch.setattr(
        postgres_test_runner,
        "cleanup_scenario_resources",
        lambda _context: {
            "cleanup_container_removed": True,
            "owned_label_absent": True,
            "port_mapping_removed": True,
            "process_group_stopped": False,
            "cleanup_run_root_removed": True,
            "foreign_containers_observed": True,
            "foreign_containers_preserved": True,
        },
    )

    outcome = _run_scenario("success", process_id=999999, process_identity="d" * 64)

    assert outcome["process_group_stopped"] is False
    assert outcome["status"] == "failed"
    assert outcome["failure_reason"] == "cleanup_failed"


def test_second_signal_during_cleanup_is_deferred_until_all_cleanup_finishes(monkeypatch) -> None:
    cleanup_steps: list[str] = []
    monkeypatch.setattr(postgres_test_runner, "start_process_scope", lambda: None)
    monkeypatch.setattr(postgres_test_runner, "docker_baseline_ids", lambda: {"foreign"})
    monkeypatch.setattr(postgres_test_runner, "ensure_image", lambda: None)
    monkeypatch.setattr(postgres_runner_cleanup, "docker_ids", lambda: {"foreign"})
    monkeypatch.setattr(postgres_test_runner, "build_docker_env", lambda _password: {})

    commands = 0

    def interrupt_before_create(argv: list[str], **_kwargs: object):
        nonlocal commands
        commands += 1
        if commands == 1:
            signal.raise_signal(signal.SIGINT)
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def signal_while_cleaning(_owner: OwnedContainer, **_kwargs: object) -> bool:
        cleanup_steps.append("container")
        signal.raise_signal(signal.SIGTERM)
        return True

    monkeypatch.setattr(postgres_test_runner, "run_command", interrupt_before_create)
    monkeypatch.setattr(postgres_runner_cleanup, "cleanup_container", signal_while_cleaning)
    monkeypatch.setattr(
        postgres_runner_cleanup,
        "verify_container_absence",
        lambda _owner: cleanup_steps.append("verify") or (True, True, True),
    )
    monkeypatch.setattr(
        postgres_runner_cleanup,
        "run_command",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    monkeypatch.setattr(postgres_runner_cleanup, "process_groups_stopped", lambda: True)

    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    try:
        outcome = _run_scenario("all", process_id=999999, process_identity="d" * 64)
    finally:
        signal.signal(signal.SIGINT, previous_int)
        signal.signal(signal.SIGTERM, previous_term)

    assert cleanup_steps == ["container", "verify"]
    assert outcome["status"] == "interrupted"
    assert outcome["child_exit_code"] == 143
