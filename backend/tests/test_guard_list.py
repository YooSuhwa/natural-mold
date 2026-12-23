"""One wrong name in guards.txt keeps the whole guards job from running."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_every_guard_names_tests_that_run() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "@tests/guards.txt"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout[-2000:]
    guards = (BACKEND / "tests/guards.txt").read_text().splitlines()
    without_tests = [
        guard
        for guard in guards
        if not re.search(rf"^{re.escape(guard)}(::|\[|$)", result.stdout, re.MULTILINE)
    ]
    assert without_tests == []
