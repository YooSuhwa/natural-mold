"""scripts/ci-failures.sh must keep the lines that say why a job failed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci-failures.sh"
GH = """#!/usr/bin/env bash
case "$*" in
  "pr view 7 "*) echo head ;;
  *"/commits/head/check-runs"*) printf '1 failure frontend\\n2 cancelled backend-unit (1)\\n' ;;
  *"/jobs/1/logs") cat log.txt ;;
  *"/jobs/2/logs") echo '##[error]The operation was canceled.' ;;
  *"/check-runs/2/annotations"*) echo 'exceeded the maximum execution time of 45m0s' ;;
  *) exit 1 ;;
esac
"""


def test_failed_names_long_errors_and_time_limits_are_shown(tmp_path: Path) -> None:
    (tmp_path / "gh").write_text(GH)
    (tmp_path / "gh").chmod(0o755)
    stamp = "2026-12-22T14:34:05.1234567Z "
    noise = f"{stamp}noise\n" * 100
    (tmp_path / "log.txt").write_text(
        f"{stamp}##[group]Run tests\n"
        f"{stamp} FAIL  src/a.test.ts > first\n"
        f"{stamp}ERROR tests/a.py - boom\n"
        f"{stamp}  a.py:1:1 - error: bad\n"
        f"{stamp}##[error]the first error\n"
        f"{noise}{stamp}##[error]\x1b[31mthe last error\n"
        "goes on without a time\n"
        f"{stamp}##[error]Process completed with exit code 1.\n"
        f"{stamp}##[group]Run the next check\n"
        f"{noise}{stamp}##[error]Process completed with exit code 2.\n"
        f"{stamp}FAILED after the last error\n"
    )

    shown = subprocess.run(
        [str(SCRIPT), "7"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert [line for line in shown if line != "noise"] == [
        "=== frontend: failure",
        " FAIL  src/a.test.ts > first",
        "ERROR tests/a.py - boom",
        "  a.py:1:1 - error: bad",
        "##[error]the first error",
        "##[error]the last error",
        "goes on without a time",
        "##[error]Process completed with exit code 1.",
        "##[error]Process completed with exit code 2.",
        "=== backend-unit (1): cancelled",
        "##[error]The operation was canceled.",
        "exceeded the maximum execution time of 45m0s",
    ]
    assert 60 < shown.count("noise") < 120
