from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from e2e_cleanup_export_paths import MAX_FILE_BYTES
from e2e_runner_execution import read_execution_receipt
from e2e_runner_receipt_io import MAX_PLAYWRIGHT_RECEIPT_BYTES, PlaywrightReceiptError


def test_failed_run_reports_a_rejected_receipt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "execution.json"
    path.write_text("incomplete payload")
    with pytest.raises(PlaywrightReceiptError, match="invalid_playwright_json"):
        read_execution_receipt(path, 1)
    diagnostic = capsys.readouterr().err
    assert "invalid_playwright_json" in diagnostic
    assert "incomplete payload" not in diagnostic


def test_failed_start_without_a_report_preserves_empty_execution(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert read_execution_receipt(tmp_path / "execution.json", 1) == ((), (), (), 0)
    assert "missing_playwright_receipt" in capsys.readouterr().err


def test_only_a_failed_start_may_report_no_tests(tmp_path: Path) -> None:
    path = tmp_path / "execution.json"
    path.write_text(json.dumps({"suites": [], "errors": [{"message": "web server failed"}]}))

    assert read_execution_receipt(path, 1) == ((), (), (), 0)
    with pytest.raises(PlaywrightReceiptError, match="empty_playwright_selection"):
        read_execution_receipt(path, 0)


def test_failed_full_run_retains_ids_and_diagnostics_with_large_attachments(tmp_path: Path) -> None:
    result = {"status": "failed", "attachments": [{"body": "A" * MAX_PLAYWRIGHT_RECEIPT_BYTES}]}
    spec = {
        "title": "connect",
        "tests": [
            {"projectName": "scripted-full", "expectedStatus": "passed", "results": [result]},
        ],
    }
    path = tmp_path / "execution.json"
    path.write_text(json.dumps({"suites": [{"file": "e2e/service.spec.ts", "specs": [spec]}]}))
    executed, skipped, failures, total = read_execution_receipt(path, 1)
    assert total == 1
    assert executed == ("scripted-full::e2e/service.spec.ts::connect",)
    assert not skipped
    assert [(f.node_id, f.status) for f in failures] == [(executed[0], "failed")]


def test_execution_report_above_export_limit_still_fails(tmp_path: Path) -> None:
    path = tmp_path / "execution.json"
    with path.open("wb") as stream:
        stream.truncate(MAX_FILE_BYTES + 1)
    with pytest.raises(PlaywrightReceiptError, match="playwright_receipt_too_large"):
        read_execution_receipt(path, 1)
