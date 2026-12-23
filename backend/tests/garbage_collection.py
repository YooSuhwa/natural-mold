"""Run full garbage collections between tests, never inside one.

A full collection walks every object alive, millions after a while, and stops the process for
seconds: longer than time limits such as the 2 s of a privacy inspection.
"""

from __future__ import annotations

import gc


def _collect_garbage() -> None:
    """Exempt the survivors from the next collection, which then walks only what is new."""
    gc.collect()
    gc.freeze()


def pytest_collection_finish() -> None:
    gc.set_threshold(700, 10, 1_000_000)
    _collect_garbage()


def pytest_runtest_logstart() -> None:
    if gc.get_count()[2] > 10:
        _collect_garbage()
