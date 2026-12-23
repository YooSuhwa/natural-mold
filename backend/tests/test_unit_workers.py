"""Parallel workers take tests from each other, so any test may run next to or after any other."""

from __future__ import annotations

import pkgutil
import sys

import app
from app.config import settings


def test_each_worker_has_a_data_folder_of_its_own(worker_id: str) -> None:
    """Tests that compare all files before and after must not see what another worker writes."""
    assert worker_id == "master" or f".moldy-test-run.{worker_id}" in settings.data_root


def test_no_test_is_the_first_to_import_a_product_module() -> None:
    product = {module.name for module in pkgutil.walk_packages(app.__path__, "app.")}
    late = sorted(product - set(sys.modules))
    assert not late, f"import these modules in conftest.py: {late}"
