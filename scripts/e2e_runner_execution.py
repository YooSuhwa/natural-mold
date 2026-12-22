"""Execution-receipt projection for isolated Playwright runs."""

from __future__ import annotations

import sys
from pathlib import Path

from e2e_cleanup_export_paths import MAX_FILE_BYTES
from e2e_runner_playwright import (
    PlaywrightOutcome,
    PlaywrightReceiptError,
    parse_playwright_execution_json,
)


def read_execution_receipt(
    path: Path, child_exit_code: int
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[PlaywrightOutcome, ...], int]:
    try:
        report = parse_playwright_execution_json(path, max_bytes=MAX_FILE_BYTES)
    except PlaywrightReceiptError as error:
        missing = isinstance(error.__cause__, FileNotFoundError)
        if child_exit_code != 0 and (missing or str(error) == "empty_playwright_selection"):
            reason = "missing_playwright_receipt" if missing else error
            print(f"Playwright execution report unavailable: {reason}", file=sys.stderr)
            return (), (), (), 0
        print(f"Playwright execution report rejected: {error}", file=sys.stderr)
        raise
    return (
        tuple(node.node_id for node in report.nodes),
        tuple(node.node_id for node in report.skipped_nodes),
        report.unexpected_outcomes,
        report.unexpected_failure_count,
    )
