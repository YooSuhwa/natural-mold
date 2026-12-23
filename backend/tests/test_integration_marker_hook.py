"""Keep every PostgreSQL test in the PostgreSQL run.

* ``tests/integration/conftest.py`` marks every test of its folder. Without the mark they would
  join the parallel unit run, where timing-sensitive tests starve (the flakes of PR #280/#282).
* The unit run leaves marked tests out. In a run of this folder alone nothing is left, and pytest
  exits with 5, which CI notices. In a full ``pytest tests/`` run the other tests hide it, so the
  PostgreSQL run selects ``-m integration`` itself.
* That run loads only the files in which ``integration_marker_scan`` sees a mark. A mark that it
  cannot see stops the unit run, which loads all files.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration_marker_scan import refuse_unseen_integration_tests

BACKEND_ROOT = Path(__file__).resolve().parent.parent


def test_plain_run_leaves_out_every_integration_test_and_is_loud() -> None:
    plain = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests/integration"],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert plain.returncode == pytest.ExitCode.NO_TESTS_COLLECTED, plain.stdout + plain.stderr
    left_out = re.search(r"^no tests collected \((\d+) deselected\)", plain.stdout, re.MULTILINE)
    assert left_out and int(left_out[1]) > 1, plain.stdout


def test_mark_that_the_postgres_run_cannot_see_stops_the_unit_run(
    request: pytest.FixtureRequest,
) -> None:
    test = pytest.Function.from_parent(request.node.parent, name="test", callobj=lambda: None)
    refuse_unseen_integration_tests([test])
    test.add_marker("integration")

    with pytest.raises(pytest.UsageError, match=r"test_integration_marker_hook\.py: integration"):
        refuse_unseen_integration_tests([test])
