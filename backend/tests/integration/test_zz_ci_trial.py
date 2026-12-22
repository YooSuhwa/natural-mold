"""A deliberate failure that shows what the CI log says. It is removed again in this branch."""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.integration


def test_deliberate_postgres_failure() -> None:
    in_ci = bool(os.environ.get("CI"))
    address = os.environ.get("DATABASE_URL")
    assert not in_ci, f"deliberate failure, the address {address} must be hidden"
