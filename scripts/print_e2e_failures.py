"""Name the browser tests that failed, using only results that passed the secret scan."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from ci_failure_output import announce, hide_credentials

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
LAST_LINES: Final = 60
CANCELED_READ: Final = "moldy.canceled-api-read.v1"


def _load(path: Path) -> dict[str, Any]:
    """Read a Playwright report, which is missing or cut off when Playwright stopped early."""
    try:
        return json.loads(path.read_text(errors="replace"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"errors": [], "suites": []}


def _error(error: dict[str, Any]) -> str:
    message = error.get("message") or error.get("value", "")
    message = message.partition("\nCall log:")[0].strip()
    if location := error.get("location"):
        message += f"\nat {location['file'].rpartition('/frontend/')[2]}:{location['line']}"
    return message


def _failed_tests(suites: list[dict[str, Any]], parents: tuple[str, ...] = ()) -> Iterator[str]:
    for suite in suites:
        for spec in suite.get("specs", []):
            for test in spec["tests"]:
                if test["status"] == "unexpected":
                    title = " > ".join((*parents, spec["title"]))
                    errors = (_error(error) for run in test["results"] for error in run["errors"])
                    yield "\n".join((f"FAILED e2e/{spec['file']}:{spec['line']} {title}", *errors))
        for child in suite.get("suites", []):
            yield from _failed_tests([child], (*parents, child["title"]))


def _canceled_reads(suites: list[dict[str, Any]]) -> int:
    count = 0
    for suite in suites:
        for spec in suite.get("specs", []):
            for test in spec["tests"]:
                count += sum(note["type"] == CANCELED_READ for note in test["annotations"])
        count += _canceled_reads(suite.get("suites", []))
    return count


def print_canceled_reads(manifest: dict[str, Any]) -> None:
    """Show how many reads the browser canceled, which no longer fails a test.

    A view that cancels its own read and never asks again shows up here as a higher number.
    """
    export = manifest["export"]
    if not export["secret_scan_passed"] or export["source_rejection"]:
        return
    suites = _load(REPO_ROOT / export["export_directory"] / "results/execution.json")["suites"]
    if not suites:
        return
    line = f"{manifest['project']}: {_canceled_reads(suites)} canceled reads"
    print(line)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(f"{line}\n\n")


def print_failures(manifest: dict[str, Any]) -> None:
    """Explain a failed run inside its own step, where the log of a failed job shows it."""
    export = manifest["export"]
    if export["secret_scan_passed"] and not export["source_rejection"]:
        results = REPO_ROOT / export["export_directory"] / "results"
        reports = [_load(results / name) for name in ("selection.json", "execution.json")]
        failures = [test for report in reports for test in _failed_tests(report["suites"])]
        failures += [
            f"STOPPED {failure['node_id']}"
            for failure in manifest["unexpected_failures"]
            if failure["status"] == "interrupted"
        ]
        if not failures:
            for log in (results / "selection.log", results / "execution.stderr.log"):
                if log.is_file():
                    lines = log.read_text(errors="replace").splitlines()[-LAST_LINES:]
                    print(hide_credentials("\n".join((f"end of {log.name}:", *lines))))
        failures += [_error(error) for report in reports for error in report["errors"]]
    else:
        failures = [f"FAILED {failure['node_id']}" for failure in manifest["unexpected_failures"]]
        if rejected := export["source_rejection"]:
            rule, file = rejected["rule_id"], rejected["artifact_path"]
            failures.append(f"secret_material: {rule} in {file}")
    for failure in failures:
        print(hide_credentials(failure))
    reason = f"{manifest['project']}: {manifest['failure_reason']}"
    print(reason)
    announce("\n".join((reason, *failures[:1])))
