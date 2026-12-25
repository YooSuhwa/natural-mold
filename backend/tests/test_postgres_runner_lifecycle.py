"""Behavior contracts for the disposable PostgreSQL runner."""

from __future__ import annotations

import json
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn, get_args

import pytest

from tests.postgres_failure_diagnostics_support import (
    _configure_failed_lifecycle_scenario,
    _run_chosen_tests,
    _test_receipt,
)
from tests.test_postgres_lane_contract import _payload, _scenario

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

import postgres_manifest_io  # noqa: E402
import postgres_runner_cleanup  # noqa: E402
import postgres_runner_process  # noqa: E402
import postgres_runner_runtime  # noqa: E402
import postgres_test_runner  # noqa: E402
from cleanup_discovery import discover_claims  # noqa: E402
from postgres_cleanup_checker import ManifestValidationError, validate_payload  # noqa: E402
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
    choose_tests,
    copy_database,
    ensure_image,
    lane_env,
    run_test_child,
)
from postgres_shards import SERIAL, SHARDS  # noqa: E402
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


def test_runner_selects_only_the_chosen_tests_and_excuses_no_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsns = build_lane_dsns(user="runner", password="dummy", port=49152, database="moldy_pg_lane_a1")
    environment = lane_env(dsns, Path("/run-root"), Path("/run-root/receipt.json"))
    commands: list[list[str]] = []

    def record_command(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("postgres_runner_runtime.run_command", record_command)
    chosen = ["tests/integration/test_a.py", "tests/authz/test_b.py::test_b[1]"]

    run_test_child(environment, "paths", *chosen)

    assert commands[0][2:] == [
        "-p",
        "tests.postgres_execution_plugin",
        "--runxfail",
        *chosen,
        "-m",
        "integration",
    ]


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
    assert {observed.pop(mode) for mode in ("all", "paths", *SHARDS)} == {1800}
    assert set(observed.values()) <= {600}


@pytest.mark.parametrize("shard", SHARDS)
@pytest.mark.parametrize("setting", [None, "1"])
def test_only_the_shards_without_time_sensitive_tests_run_in_workers(
    monkeypatch: pytest.MonkeyPatch, shard: ScenarioKind, setting: str | None
) -> None:
    calls: list[tuple[list[str], str]] = []

    def record_command(
        argv: list[str], *, env: dict[str, str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append((argv, env["MOLDY_PG_SHARD"]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("postgres_runner_runtime.run_command", record_command)
    monkeypatch.delenv("MOLDY_PG_WORKERS", raising=False)
    if setting:
        monkeypatch.setenv("MOLDY_PG_WORKERS", setting)
    dsns = build_lane_dsns(user="runner", password="dummy", port=49152, database="moldy_pg_lane_a1")

    run_test_child(lane_env(dsns, Path("/run-root"), Path("/run-root/receipt.json")), shard)

    ((command, given_shard),) = calls
    assert given_shard == shard
    options = command[command.index("integration") + 1 :]
    if setting or shard == SERIAL:
        assert options == []
    else:
        assert options == ["-n", "4", "--dist", "worksteal", "--max-worker-restart", "0"]


def test_a_failed_copy_of_the_database_shows_what_postgres_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_url: str, *, autocommit: bool) -> NoReturn:
        raise postgres_runner_runtime.psycopg.OperationalError("No space left on device")

    def docker_logs(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
        assert argv == ["docker", "logs", "--tail", "50", "container"]
        return subprocess.CompletedProcess(argv, 0, "", "PANIC: could not write to file")

    monkeypatch.setattr(postgres_runner_runtime.psycopg, "connect", refuse)
    monkeypatch.setattr(postgres_runner_runtime, "run_command", docker_logs)

    with pytest.raises(RunnerError, match="worker_database_failed") as failure:
        copy_database("container", "postgresql://loopback", "moldy_pg_lane_a1", 4)

    assert "No space left on device" in failure.value.output
    assert "PANIC: could not write to file" in failure.value.output


_TESTS_WITH_DATABASE = """import os
import pytest

if "DATABASE_URL" in os.environ:
    raise RuntimeError("the lookup knows the database of the person")

@pytest.mark.integration
@pytest.mark.parametrize("kind", ["open", "a::b"])
def test_join(kind): pass

def test_name(): pass
"""


@pytest.fixture
def small_repository(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Let the real pytest read a few files, in a repository that a test may break."""
    repository = tmp_path / "repository"
    for name, content in {
        "../test_outside.py": _TESTS_WITH_DATABASE,
        "scripts/tool.py": "",
        "backend/pytest.ini": "[pytest]\nmarkers = integration\naddopts = -m 'not integration'\n",
        "backend/tests/test_rooms.py": _TESTS_WITH_DATABASE,
        "backend/tests/test_unit.py": "def test_unit(): pass\n",
        "backend/tests/test_broken.py": "import module_that_nobody_wrote\n",
        "backend/tests/notes.txt": "",
    }.items():
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_text(content)
    (repository / "backend/.venv").symlink_to(BACKEND_ROOT / ".venv")
    (repository / "backend/tests/test_link.py").symlink_to(tmp_path / "test_outside.py")
    for module in (postgres_runner_runtime, postgres_manifest_io, postgres_test_runner):
        monkeypatch.setattr(module, "REPO_ROOT", repository)
    for module in (postgres_runner_runtime, postgres_runner_process):
        monkeypatch.setattr(module, "BACKEND_ROOT", repository / "backend")
    monkeypatch.setenv("DATABASE_URL", "the database of the person who runs the tests")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.chdir(repository)
    return repository


@pytest.mark.parametrize(
    ("folder", "given", "target"),
    [
        (".", "tests/test_rooms.py::test_join[open]", "tests/test_rooms.py::test_join[open]"),
        ("backend", "backend/tests/test_rooms.py::test_join", "tests/test_rooms.py::test_join"),
        ("backend/tests", "test_rooms.py", "tests/test_rooms.py"),
        ("scripts", "../backend/tests/test_rooms.py", "tests/test_rooms.py"),
        ("..", "tests/test_rooms.py::test_join[a::b]", "tests/test_rooms.py::test_join[a::b]"),
    ],
)
def test_a_test_is_found_from_the_folder_in_which_a_person_works(
    monkeypatch: pytest.MonkeyPatch, small_repository: Path, folder: str, given: str, target: str
) -> None:
    monkeypatch.chdir(small_repository / folder)

    assert choose_tests([given]) == [target]
    assert list(small_repository.parent.glob(".moldy-test-run.*")) == []


@pytest.mark.parametrize(
    ("given", "reason"),
    [
        ("tests/test_gone.py", "없는 파일입니다"),
        ("tests", "폴더입니다"),
        ("../test_outside.py", "저장소 밖에 있는 파일입니다"),
        ("tests/test_link.py", "저장소 밖에 있는 파일입니다"),
        ("scripts/tool.py", "backend/tests의 테스트 파일이 아닙니다"),
        ("tests/notes.txt", "backend/tests의 테스트 파일이 아닙니다"),
        ("tests/test_unit.py", "PostgreSQL 통합 테스트가 없는 파일입니다"),
        ("tests/test_rooms.py::test_name", "이런 이름의 PostgreSQL 통합 테스트가 없습니다"),
        ("tests/test_rooms.py::test_jo", "이런 이름의 PostgreSQL 통합 테스트가 없습니다"),
        ("tests/test_rooms.py::test_join[x]", "이런 이름의 PostgreSQL 통합 테스트가 없습니다"),
    ],
)
def test_refused_name_is_explained_before_a_container_starts(
    monkeypatch: pytest.MonkeyPatch,
    small_repository: Path,
    capsys: pytest.CaptureFixture[str],
    given: str,
    reason: str,
) -> None:
    started: list[str] = []
    monkeypatch.setattr(
        postgres_test_runner, "_run_scenario", lambda kind, *_targets, **_kw: started.append(kind)
    )
    monkeypatch.setattr(sys, "argv", ["runner", "paths", "tests/test_rooms.py", given])

    with pytest.raises(SystemExit) as refused:
        postgres_test_runner.main()

    assert refused.value.code == 64
    assert capsys.readouterr().err.startswith(f"{given}: {reason}")
    assert started == []
    assert list(small_repository.glob(".omo/**/*.json")) == []


def test_file_that_does_not_load_shows_its_error_instead_of_a_container(
    small_repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        choose_tests(["tests/test_rooms.py", "tests/test_broken.py"])

    assert refused.value.code == 64
    shown = capsys.readouterr()
    assert "No module named 'module_that_nobody_wrote'" in shown.out
    assert "테스트 파일을 불러오지 못해" in shown.err


def test_slow_lookup_is_explained_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, small_repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def slow(argv: list[str], *, timeout: float = 120, **_: object) -> NoReturn:
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(postgres_runner_runtime, "run_command", slow)

    with pytest.raises(SystemExit) as refused:
        choose_tests(["tests/test_rooms.py"])

    assert refused.value.code == 64
    explained = capsys.readouterr().err
    assert explained.startswith("테스트를 찾는 데 120초가 넘게 걸려 멈췄습니다.")
    assert explained.endswith("tests/test_rooms.py\n")


def _isolated_script(tmp_path: Path) -> Path:
    script_dir = tmp_path / "scripts"
    python_dir = tmp_path / "backend" / ".venv" / "bin"
    script_dir.mkdir(parents=True)
    python_dir.mkdir(parents=True)
    script = script_dir / "run-isolated-postgres-tests.sh"
    shutil.copy2(BACKEND_ROOT.parent / "scripts" / script.name, script)
    fake_python = python_dir / "python"
    fake_python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    fake_python.chmod(0o700)
    return script


def test_shell_hands_over_the_names_as_typed(tmp_path: Path) -> None:
    script = _isolated_script(tmp_path)

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        command = ["/bin/bash", str(script), *arguments]
        return subprocess.run(command, capture_output=True, text=True, check=False)

    typed = ["paths", "tests/a.py", "tests/b.py::test_x[two words]", "--manifest", "x.json"]
    assert run(*typed).stdout.splitlines()[1:] == typed
    assert run("shard-1", "--manifest", "x.json").stdout.splitlines()[1:] == [
        "shard-1",
        "--manifest",
        "x.json",
    ]
    for refused in (
        ["paths"],
        ["paths", "--manifest", "x.json"],
        ["shard-1", "tests/a.py", "--manifest", "x.json"],
        ["shard-1", "--manifest", "x.json", "-k", "x"],
        ["stream-resume", "--manifest", "x.json"],
    ):
        assert run(*refused).returncode == 64, refused


@pytest.mark.parametrize("option", [[], ["-x"]])
def test_chosen_tests_can_stop_at_the_first_failure(
    monkeypatch: pytest.MonkeyPatch, small_repository: Path, option: list[str]
) -> None:
    def scenario(kind: str, *targets: str, **_: object) -> NoReturn:
        raise SystemExit(f"{kind} {targets}")

    monkeypatch.setattr(postgres_test_runner, "_run_scenario", scenario)
    monkeypatch.setattr(sys, "argv", ["runner", "paths", *option, "tests/test_rooms.py"])

    with pytest.raises(SystemExit) as asked:
        postgres_test_runner.main()

    assert asked.value.code == f"paths {('tests/test_rooms.py', *option)}"


def test_chosen_tests_that_pass_are_counted_and_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = {**_test_receipt(), "failed_node_ids": []}

    exit_code, payload, checked = _run_chosen_tests(monkeypatch, tmp_path, receipt, 0, "")

    assert (exit_code, checked) == (0, True)
    assert capsys.readouterr().out.splitlines()[-1] == "테스트 1개 가운데 1개가 통과했습니다."
    validate_payload(payload)
    assert payload["mode"] == "paths"
    scenarios = payload["scenarios"]
    assert isinstance(scenarios, list)
    assert "collection_sha256" not in scenarios[0], "CI would count this run as one of its shards"


@pytest.mark.parametrize(
    ("option", "name"),
    [
        ([], "paths-*.json"),
        (
            ["--manifest", ".omo/evidence/project-restart-consolidated-roadmap/own.json"],
            "own.json",
        ),
    ],
)
def test_interrupt_while_the_tests_are_looked_up_is_recorded_as_chosen_tests(
    monkeypatch: pytest.MonkeyPatch, small_repository: Path, option: list[str], name: str
) -> None:
    monkeypatch.setattr(
        postgres_test_runner, "choose_tests", lambda _requested: signal.raise_signal(signal.SIGINT)
    )
    monkeypatch.setattr(sys, "argv", ["runner", "paths", "tests/test_rooms.py", *option])
    monkeypatch.chdir(small_repository / "backend")

    assert postgres_test_runner.main() == 130

    (manifest,) = small_repository.glob(f".omo/**/{name}")
    payload = json.loads(manifest.read_text())
    validate_payload(payload)
    assert (payload["mode"], payload["status"]) == ("paths", "interrupted")


@pytest.mark.parametrize(
    ("warnings", "exit_code", "reason"),
    [
        ([], 0, ""),
        (
            ["SAWarning"],
            1,
            "resource_warning\npostgres diagnostic: status=interrupted mode=paths scenario=paths ",
        ),
    ],
)
def test_checker_of_ci_decides_how_the_command_ends(
    tmp_path: Path, warnings: list[str], exit_code: int, reason: str
) -> None:
    """The manifest names the process that asks, which the checker refuses while it lives."""
    program = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import postgres_test_runner as runner
from postgres_runner_runtime import process_identity_sha256
scenario = runner._early_interrupt_outcome(
    2, process_id=os.getpid(), process_identity=process_identity_sha256(), mode="paths"
)
scenario["warning_hits"] = json.loads(sys.argv[3])
manifest = Path(sys.argv[2])
manifest.write_text(
    json.dumps(
        {
            "schema_version": 1,
            "mode": "paths",
            "status": "interrupted",
            "concurrent_pair": False,
            "scenarios": [scenario],
        }
    )
)
print("shown before")
runner._check_like_ci(manifest)
"""
    scripts = str(BACKEND_ROOT.parent / "scripts")
    manifest = str(tmp_path / "paths.json")

    ended = subprocess.run(
        [sys.executable, "-c", program, scripts, manifest, json.dumps(warnings)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert (ended.returncode, ended.stdout) == (exit_code, "shown before\n"), ended.stderr
    assert reason in ended.stderr


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"executed_node_ids": []}, "node_execution_mismatch"),
        ({"selected_node_ids": [], "executed_node_ids": []}, "node_execution_mismatch"),
        ({"deselected_node_ids": ["tests/a.py::test_a"]}, "deselected_nodes"),
        ({"failed_node_ids": ["tests/a.py::test_a"]}, "failed_nodes"),
        ({"skipped_node_ids": ["tests/a.py::test_a"]}, "skipped_nodes"),
    ],
)
@pytest.mark.parametrize("mode", ["paths", "shard-1"])
def test_chosen_tests_follow_the_rules_of_a_shard(
    mode: str, change: dict[str, list[str]], reason: str
) -> None:
    scenario = _scenario(mode)
    validate_payload(_payload(mode, scenario))
    receipt = scenario["test_receipt"]
    assert isinstance(receipt, dict)
    receipt.update(change)

    with pytest.raises(ManifestValidationError, match=f"^{reason}$"):
        validate_payload(_payload(mode, scenario))


@pytest.mark.parametrize("lane", ["all", "shard-1"])
def test_chosen_tests_do_not_stand_in_for_a_lane_of_ci(tmp_path: Path, lane: str) -> None:
    payload = _payload("paths", _scenario("paths"))
    (tmp_path / "chosen.json").write_text(json.dumps(payload))

    with pytest.raises(ManifestValidationError):
        validate_payload({**payload, "mode": lane})
    with pytest.raises(ManifestValidationError, match="^paths_scenarios$"):
        validate_payload(_payload("paths", _scenario(lane)))
    assert discover_claims(tmp_path, temp_parents=())[1].receipts == ()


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
    monkeypatch.setattr(postgres_test_runner, "docker_ids", lambda: {"foreign"})
    monkeypatch.setattr(postgres_test_runner, "ensure_image", lambda: None)
    monkeypatch.setattr(postgres_runner_cleanup, "process_groups_stopped", lambda: True)
    monkeypatch.setattr(postgres_test_runner, "build_docker_env", lambda _password: {})
    monkeypatch.setattr(
        postgres_test_runner,
        "build_docker_run_argv",
        lambda owner, **_: captured_owner.append(owner) or ["docker", "run"],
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
    monkeypatch.setattr(postgres_test_runner, "docker_ids", lambda: {"foreign"})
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
    monkeypatch.setattr(postgres_test_runner, "docker_ids", lambda: {"foreign"})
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
