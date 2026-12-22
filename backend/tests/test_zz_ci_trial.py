"""Deliberate failures that show what the CI log says. They are removed again in this branch."""

from __future__ import annotations

import os

TRIAL: int = "a deliberate type error"


def test_deliberate_unit_failure() -> None:
    in_ci = bool(os.environ.get("CI"))
    assert not in_ci, "deliberate unit test failure"
