"""A failed browser run must name its tests from results that passed the secret scan."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import print_e2e_failures  # noqa: E402

CANCELED_READ = "moldy.canceled-api-read.v1"
_LOCATION = {"file": "/tmp/run-root/frontend/e2e/smoke.spec.ts", "line": 99, "column": 53}
_HELPER = "/tmp/run-root/frontend/src/lib/time.ts"
_MESSAGE = (
    "Error: \x1b[2mexpect(\x1b[22mlocator).toBeVisible() failed\n\nExpected: visible\n"
    "Error: element(s) not found\n\nCall log:\n  - waiting for getByText('새 도구')\n"
)


def _manifest(root: Path, **results: str) -> dict[str, Any]:
    directory = root / "output/run/results"
    directory.mkdir(parents=True)
    for name, content in results.items():
        (directory / name.replace("__", ".")).write_text(content)
    return {
        "project": "scripted-smoke",
        "failure_reason": "playwright_failed",
        "unexpected_failures": [],
        "export": {
            "secret_scan_passed": True,
            "source_rejection": None,
            "export_directory": "output/run",
        },
    }


def _report(*tests: tuple[str, str], errors: list[dict[str, Any]] | None = None) -> str:
    specs = [
        {
            "title": title,
            "file": "smoke.spec.ts",
            "line": 92,
            "tests": [
                {
                    "status": status,
                    "annotations": [{"type": CANCELED_READ, "description": "/api/agents"}],
                    "results": [
                        {
                            "status": "passed" if status == "expected" else "failed",
                            "errors": []
                            if status == "expected"
                            else [{"message": _MESSAGE, "location": _LOCATION}],
                        }
                    ],
                }
            ],
        }
        for title, status in tests
    ]
    pages = {"title": "Static pages", "specs": specs}
    suites = [{"title": "smoke.spec.ts", "specs": [], "suites": [pages]}] if tests else []
    return json.dumps({"suites": suites, "errors": errors or []})


def test_failed_test_is_named_with_its_place_and_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    thrown = {"value": "'teardown failed'", "location": {**_LOCATION, "file": _HELPER, "line": 4}}
    report = _report(
        ("dashboard loads", "expected"), ("tools page loads", "unexpected"), errors=[thrown]
    )

    print_e2e_failures.print_failures(_manifest(tmp_path, execution__json=report))

    failure = (
        "FAILED e2e/smoke.spec.ts:92 Static pages > tools page loads\n"
        "Error: expect(locator).toBeVisible() failed\n\n"
        "Expected: visible\nError: element(s) not found\nat e2e/smoke.spec.ts:99\n"
    )
    teardown = "'teardown failed'\nat src/lib/time.ts:4\n"
    shown = capsys.readouterr().out
    assert shown.startswith(f"{failure}{teardown}scripted-smoke: playwright_failed\n::error::")
    assert "dashboard" not in shown
    assert f"scripted-smoke: playwright_failed\n{failure}" in summary.read_text()


def test_run_that_stopped_before_its_tests_shows_the_error_and_the_end_of_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)
    log = "\n".join([*(f"line {number}" for number in range(100)), "Cookie: canary"])
    error = {"message": "Error: Process from config.webServer was not able to start."}

    print_e2e_failures.print_failures(
        _manifest(
            tmp_path,
            selection__json=_report(("not run yet", "skipped")),
            execution__json=_report(errors=[error]),
            execution__stderr__log=log,
        )
    )

    shown = capsys.readouterr().out.splitlines()
    assert error["message"] in shown
    assert "line 99" in shown
    assert "line 1" not in shown
    assert "Cookie: [hidden]" in shown


def test_run_that_reached_its_time_limit_names_the_test_that_was_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)
    error = {"message": "Timed out waiting 1800s for the test suite to run"}
    report = _report(("dashboard loads", "expected"), errors=[error])
    manifest = _manifest(tmp_path, execution__json=report, execution__stderr__log="server log")
    node = "scripted-full::e2e/smoke.spec.ts::tools page loads"
    manifest["unexpected_failures"] = [{"node_id": node, "status": "interrupted"}]

    print_e2e_failures.print_failures(manifest)

    shown = capsys.readouterr().out
    assert shown.startswith(f"STOPPED {node}\n{error['message']}\n")
    assert "server log" not in shown


def test_run_without_a_report_shows_why_the_test_list_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)

    manifest = _manifest(tmp_path, selection__log="Error: bad playwright.config")
    cut_off = '{"suites": [{"title": "가'.encode()[:-1]
    (tmp_path / "output/run/results/selection.json").write_bytes(cut_off)

    print_e2e_failures.print_failures(manifest)

    assert "Error: bad playwright.config" in capsys.readouterr().out.splitlines()


def test_canceled_reads_are_counted_in_the_log_and_the_run_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    report = json.loads(_report(("dashboard loads", "expected"), ("tools page loads", "expected")))
    notes = report["suites"][0]["suites"][0]["specs"][0]["tests"][0]["annotations"]
    notes += [dict(notes[0]), {"type": "moldy.network-failure.v1", "description": "other"}]

    print_e2e_failures.print_canceled_reads(_manifest(tmp_path, execution__json=json.dumps(report)))

    assert capsys.readouterr().out == "scripted-smoke: 3 canceled reads\n"
    assert summary.read_text() == "scripted-smoke: 3 canceled reads\n\n"


def test_run_without_results_has_no_count_of_canceled_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)

    print_e2e_failures.print_canceled_reads(_manifest(tmp_path))

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("problem", ["secret_scan", "source_rejection"])
def test_rejected_results_are_not_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
) -> None:
    monkeypatch.setattr(print_e2e_failures, "REPO_ROOT", tmp_path)
    manifest = _manifest(tmp_path, execution__json=_report(("canary", "unexpected")))
    if problem == "secret_scan":
        manifest["export"]["secret_scan_passed"] = False
    else:
        manifest["export"]["source_rejection"] = {
            "rule_id": "sensitive_assignment",
            "artifact_path": "results/execution.log",
        }
    manifest["unexpected_failures"] = [{"node_id": "scripted-smoke::e2e/smoke.spec.ts::loads"}]

    print_e2e_failures.print_canceled_reads(manifest)
    print_e2e_failures.print_failures(manifest)

    shown = capsys.readouterr().out
    assert "canceled reads" not in shown
    assert "FAILED scripted-smoke::e2e/smoke.spec.ts::loads" in shown.splitlines()
    assert "canary" not in shown
    rejected = "secret_material: sensitive_assignment in results/execution.log"
    assert (rejected in shown.splitlines()) is (problem == "source_rejection")
