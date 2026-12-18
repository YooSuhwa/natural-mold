"""Child-failure evidence contracts for the disposable PostgreSQL runner."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.postgres_failure_diagnostics_support import (
    STRUCTURAL_RECORD_CHAR_LIMIT,
    STRUCTURAL_RECORD_LIMIT,
    _configure_failed_lifecycle_scenario,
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


def test_blocked_heartbeat_failure_reaches_ci_with_its_stage_and_reason(tmp_path: Path) -> None:
    job = "conversation.room.run@v4"
    node = (
        "tests/integration/test_conversation_worker_ownership.py::"
        f"test_a_blocked_database_heartbeat_cannot_extend_a_chat_lease_in_memory[{job}]"
    )
    record = f"heartbeat check: {job} / wait for lease loss (5s) / TimeoutError"
    output = "\n".join(
        [
            *["tests/other.py:11: in other_frame"] * STRUCTURAL_RECORD_LIMIT,
            f"E           {record}",
            f"E           {record}: private exception detail",
        ]
    )
    diagnostics = build_child_failure_diagnostics(output)
    assert diagnostics["records"][0] == record
    diagnostics["records"].extend(
        [
            f"{record}: private manifest detail",
            "FAILED tests/other.py::test_other - TimeoutError",
            "FAILED tests/other.py::test_other - TimeoutError: private exception text",
        ]
    )
    manifest = tmp_path / "failed.json"
    manifest.write_text(
        json.dumps(
            {
                "scenarios": [
                    {
                        "test_receipt": {"failed_node_ids": [node]},
                        "child_failure_diagnostics": diagnostics,
                    }
                ]
            }
        )
    )
    reporter = Path(__file__).resolve().parents[2] / "scripts/postgres_failure_diagnostics.py"
    lines = subprocess.check_output([sys.executable, str(reporter), str(manifest)], text=True)
    assert f"failed node: {node}" in lines.splitlines()
    assert f"failure record: {record}" in lines.splitlines()
    assert "failure record: tests/other.py:11:in other_frame" in lines.splitlines()
    assert "failure record: FAILED tests/other.py::test_other - TimeoutError" in lines.splitlines()
    assert "private" not in lines


def test_company_failure_survives_cleanup_failure_without_message_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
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
