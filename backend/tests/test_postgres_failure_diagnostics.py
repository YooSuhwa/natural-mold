"""Child-failure evidence contracts for the disposable PostgreSQL runner."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.postgres_failure_diagnostics_support import (
    STRUCTURAL_RECORD_CHAR_LIMIT,
    STRUCTURAL_RECORD_LIMIT,
    _configure_failed_lifecycle_scenario,
    _run_chosen_tests,
    _test_receipt,
    build_child_failure_diagnostics,
    postgres_test_runner,
)


def test_failed_lifecycle_retains_redacted_traceback_after_owned_root_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    child_output = "\n".join(
        [
            "_____ test_archive_first _____",
            "tests/integration/test_agent_lifecycle_chat_races.py:91: in test_archive_first",
            "Authorization: Bearer dummy-bearer-secret",
            "Cookie: moldy_at=dummy-cookie-secret",
            "tests/integration/test_agent_lifecycle_chat_races.py:103: AssertionError",
            'sqlalchemy.exc.ProgrammingError: column "signup_app" '
            'of relation "users" does not exist',
            "x" * 13_000,
        ]
    )
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, child_output)

    outcome = postgres_test_runner._run_scenario(
        "agent-lifecycle", process_id=999999, process_identity="d" * 64
    )

    assert outcome["failure_reason"] == "child_exit", outcome
    assert outcome["cleanup_run_root_removed"] is True
    assert not Path(str(outcome["run_root"])).exists()
    diagnostics = outcome["child_failure_diagnostics"]
    assert isinstance(diagnostics, dict)
    serialized = json.dumps(diagnostics, sort_keys=True)
    assert "test_agent_lifecycle_chat_races.py:91:in test_archive_first" in serialized
    assert "test_agent_lifecycle_chat_races.py:103:AssertionError" in serialized
    assert "dummy-bearer-secret" not in serialized
    assert "dummy-cookie-secret" not in serialized
    assert diagnostics["raw_output_chars"] == len(child_output)
    assert diagnostics["raw_output_retained"] is False
    assert diagnostics["structural_records_truncated"] is False
    assert diagnostics["schema_identifiers"] == ["column:signup_app", "relation:users"]


def test_failed_all_retains_redacted_traceback_after_owned_root_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    child_output = "\n".join(
        [
            "_____ test_all_mode_failure _____",
            "tests/integration/test_company_administration.py:41: in test_all_mode_failure",
            "Authorization: Bearer dummy-all-bearer-secret",
            "tests/integration/test_company_administration.py:52: AssertionError",
            'sqlalchemy.exc.ProgrammingError: column "signup_app" '
            'of relation "users" does not exist',
        ]
    )
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, child_output)

    outcome = postgres_test_runner._run_scenario(
        "all", process_id=999999, process_identity="d" * 64
    )

    assert outcome["failure_reason"] == "child_exit", outcome
    assert outcome["cleanup_run_root_removed"] is True
    diagnostics = outcome["child_failure_diagnostics"]
    assert isinstance(diagnostics, dict)
    serialized = json.dumps(diagnostics, sort_keys=True)
    assert "test_company_administration.py:41:in test_all_mode_failure" in serialized
    assert "test_company_administration.py:52:AssertionError" in serialized
    assert "dummy-all-bearer-secret" not in serialized


def test_failure_diagnostics_reports_record_and_text_truncation_without_values() -> None:
    long_path = f"tests/{'a' * 600}.py:1: in test_long_path"
    locations = [f"tests/example_{index}.py:2: in test_failure" for index in range(69)]
    output = "\n".join([long_path, *locations, "Authorization: Bearer never-retain-this-value"])

    diagnostics = build_child_failure_diagnostics(output)

    assert diagnostics["structural_record_count"] == STRUCTURAL_RECORD_LIMIT
    assert diagnostics["omitted_structural_record_count"] == 6
    assert diagnostics["structural_records_truncated"] is True
    assert diagnostics["record_text_truncated_count"] == 1
    assert all(len(record) <= STRUCTURAL_RECORD_CHAR_LIMIT for record in diagnostics["records"])
    assert "never-retain-this-value" not in json.dumps(diagnostics, sort_keys=True)


def test_failure_diagnostics_accepts_only_safe_pipe_indented_exception_group_lines() -> None:
    output = "\n".join(
        [
            "  | tests/integration/test_agent_lifecycle_chat_races.py:91: in test_archive_first",
            "  | tests/integration/test_agent_lifecycle_chat_races.py:103: AssertionError",
            "  | Authorization: Bearer pipe-secret-must-not-survive",
            "  | local_secret=another-pipe-secret",
            "  | ../../outside.py:3: in malformed_path",
            "  | tests/integration/test_agent_lifecycle_chat_races.py:not-a-line: ValueError",
        ]
    )

    diagnostics = build_child_failure_diagnostics(output)

    assert diagnostics["records"] == [
        "tests/integration/test_agent_lifecycle_chat_races.py:91:in test_archive_first",
        "tests/integration/test_agent_lifecycle_chat_races.py:103:AssertionError",
    ]
    serialized = json.dumps(diagnostics, sort_keys=True)
    assert "pipe-secret-must-not-survive" not in serialized
    assert "another-pipe-secret" not in serialized
    assert "outside.py" not in serialized
    assert "not-a-line" not in serialized


def test_blocked_heartbeat_failure_keeps_its_stage_and_reason() -> None:
    record = "heartbeat check: conversation.room.run@v4 / wait for lease loss (5s) / TimeoutError"
    output = "\n".join(
        [
            *["tests/other.py:11: in other_frame"] * STRUCTURAL_RECORD_LIMIT,
            f"E           {record}",
            f"E           {record}: private exception detail",
        ]
    )
    records = build_child_failure_diagnostics(output)["records"]
    assert records[0] == record
    assert "private" not in json.dumps(records)


def test_failed_run_shows_the_failure_in_its_own_log_without_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    failed = "FAILED tests/integration/test_chat_races.py::test_archive_first - OperationalError"
    child_output = "\n".join(
        [
            "progress before the failures",
            "=================================== FAILURES ===================================",
            "_____ test_archive_first _____",
            "E   OperationalError: postgresql+asyncpg://moldy:dummy-dsn@127.0.0.1:49152/db refused",
            "E   password database-password was rejected",
            "Authorization: Bearer dummy-bearer-secret",
            "Cookie: theme=dark; moldy_at=dummy-cookie-secret",
            "E   assert {'api_key': 'dummy-api-key'} == {}",
            "ERROR: printed by the test",
            "=========================== short test summary info ============================",
            failed,
        ]
    )
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, child_output)

    outcome = postgres_test_runner._run_scenario(
        "agent-lifecycle", process_id=999999, process_identity="d" * 64
    )

    shown = capsys.readouterr().out
    assert outcome["collection_ms"] == 1500
    assert "gc pauses over 200 ms: 2, inside a test: 1, longest 250 ms" in shown.splitlines()
    assert "gc pause of 250 ms in tests/example.py::test_failure[[hidden]]" in shown.splitlines()
    assert [line for line in shown.splitlines() if line.startswith("memory blocks")] == [
        f"memory blocks left in use by tests/test_{count}.py: {count}" for count in (7, 6, 5, 4, 3)
    ]
    assert "E   OperationalError: [address] refused" in shown.splitlines()
    assert "progress before the failures" not in shown
    error = f"PostgreSQL agent-lifecycle: child_exit {failed}"
    assert f"::error::{error}" in shown.splitlines()
    assert error in summary.read_text().splitlines()
    for value in ("dummy-", "database-password", "49152"):
        assert value not in shown + summary.read_text()


def test_failed_chosen_tests_show_their_output_and_then_how_many_passed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    failed = "FAILED tests/example.py::test_failure - AssertionError: why"
    output = f"=== FAILURES ===\nE   AssertionError: why\n=== short test summary info ===\n{failed}"
    names = [f"tests/example.py::test_{ending}" for ending in ("failure", "pass", "skip_in_body")]
    receipt = {
        **_test_receipt(),
        "selected_node_ids": names,
        "executed_node_ids": names,
        "skipped_node_ids": names[2:],
        "selected_sha256": hashlib.sha256("\n".join(names).encode()).hexdigest(),
    }

    exit_code, payload, checked = _run_chosen_tests(monkeypatch, tmp_path, receipt, 1, output)

    assert (exit_code, payload["status"], checked) == (1, "failed", False)
    shown = capsys.readouterr().out.splitlines()
    assert "E   AssertionError: why" in shown
    assert shown[-2:] == [
        f"PostgreSQL paths: child_exit {failed}",
        "테스트 3개 가운데 1개가 통과했습니다.",
    ]


def test_failure_before_the_tests_keeps_its_code_and_shows_its_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, "unused")

    def two_heads(_environment: dict[str, str]) -> tuple[str, str, str, bool]:
        raise postgres_test_runner.RunnerError(
            "alembic_head_count", "m70 (head)\nm71 (head)\npassword database-password"
        )

    monkeypatch.setattr(postgres_test_runner, "alembic_state", two_heads)

    outcome = postgres_test_runner._run_scenario(
        "agent-lifecycle", process_id=999999, process_identity="d" * 64
    )

    shown = capsys.readouterr().out
    assert outcome["failure_reason"] == "alembic_head_count"
    assert "PostgreSQL agent-lifecycle: alembic_head_count" in shown.splitlines()
    assert "m71 (head)" in shown.splitlines()
    assert "database-password" not in shown + json.dumps(outcome)


def test_container_that_docker_refuses_shows_the_answer_of_docker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, "unused")
    refused = subprocess.CompletedProcess(["docker"], 125, "", "pull rate limit")
    monkeypatch.setattr(postgres_test_runner, "run_command", lambda *_args, **_kwargs: refused)

    postgres_test_runner._run_scenario(
        "agent-lifecycle", process_id=999999, process_identity="d" * 64
    )

    shown = capsys.readouterr().out.splitlines()
    assert "pull rate limit" in shown
    assert "PostgreSQL agent-lifecycle: container_create_failed" in shown


def test_unexpected_error_shows_its_traceback_without_the_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, "unused")

    def broken(_id: str, _url: str) -> str:
        raise ValueError("rejected database-password")

    monkeypatch.setattr(postgres_test_runner, "wait_ready", broken)

    postgres_test_runner._run_scenario(
        "agent-lifecycle", process_id=999999, process_identity="d" * 64
    )

    shown = capsys.readouterr().out
    assert "ValueError: rejected [hidden]" in shown.splitlines()
    assert "PostgreSQL agent-lifecycle: ValueError" in shown.splitlines()
    assert "database-password" not in shown


def test_failed_migration_command_keeps_its_output(monkeypatch: pytest.MonkeyPatch) -> None:
    import postgres_runner_runtime as runtime

    failed = subprocess.CompletedProcess(["alembic"], 1, "", "bad revision")
    monkeypatch.setattr(runtime, "run_command", lambda *_args, **_kwargs: failed)

    with pytest.raises(runtime.RunnerError, match="alembic_head_count") as error:
        runtime.alembic_state({})
    assert error.value.output == "bad revision"


def test_company_failure_survives_cleanup_failure_without_message_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = "app/conversation_gate/ingress.py:303: GateRejected: private-canary"
    _configure_failed_lifecycle_scenario(monkeypatch, tmp_path, output)
    cleanup = postgres_test_runner.cleanup_scenario_resources

    def failed_cleanup(context: postgres_test_runner.CleanupContext) -> dict[str, object]:
        return {**cleanup(context), "foreign_containers_preserved": False}

    monkeypatch.setattr(postgres_test_runner, "cleanup_scenario_resources", failed_cleanup)
    outcome = postgres_test_runner._run_scenario(
        "company-administration", process_id=999999, process_identity="d" * 64
    )
    assert outcome["failure_reason"] == "cleanup_failed"
    diagnostics = outcome["child_failure_diagnostics"]
    assert isinstance(diagnostics, dict)
    assert diagnostics["records"] == ["app/conversation_gate/ingress.py:303:GateRejected"]
    assert outcome["failure_before_cleanup"] == "child_exit"
    assert "private-canary" not in json.dumps(outcome)
    shown = capsys.readouterr().out.splitlines()
    failure = f"PostgreSQL company-administration: cleanup_failed after child_exit {output}"
    assert failure in shown


def test_recovery_timings_accept_only_known_phases_and_bounded_milliseconds() -> None:
    valid = ["recovery timing: members 60ms", "recovery timing: leader 317ms"]
    rejected = [
        "recovery timing: tenant 2ms",
        "recovery timing: connected 12345678ms",
        valid[0] + " private",
        "recovery timing: api -2ms",
    ]
    output = "\n".join(f"E     {record}" for record in valid + rejected)
    assert build_child_failure_diagnostics(output)["records"] == valid
