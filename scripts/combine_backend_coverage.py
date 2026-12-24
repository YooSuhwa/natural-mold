"""Prove that every unit test file ran in one shard and enforce the floor on merged coverage."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from collections import Counter
from functools import cache
from pathlib import Path

from coverage import Coverage, CoverageData

from check_coverage_baseline import (
    CoverageContractError,
    baseline_source_commit,
    check_backend,
    check_update,
    hand_over,
)
from ci_failure_output import announce
from project_gate_toolchain import resolve_provenance, verify_provenance
from run_coverage_gate import OUTSIDE_UNIT_SHARDS, SHARDS


def tracked_tests(backend: Path) -> set[str]:
    wanted = [f":(glob)tests/**/{name}" for name in ("test_*.py", "*_test.py")]
    left_out = [f":(exclude){path}" for path in OUTSIDE_UNIT_SHARDS]
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *wanted, *left_out], cwd=backend, text=True
    )
    return set(filter(None, listed.split("\0")))


def verified_test_count(shards: list[Path], commit: str, backend: Path) -> int:
    receipts = {shard.name: json.loads((shard / "receipt.json").read_text()) for shard in shards}
    loads = Counter(file for receipt in receipts.values() for file in receipt["files"])
    runs = Counter(node for receipt in receipts.values() for node in receipt["executed"])
    tracked = tracked_tests(backend)
    problems = [f"loaded by {count} shards: {file}" for file, count in loads.items() if count > 1]
    problems += [f"run {count} times: {node}" for node, count in runs.items() if count > 1]
    problems += [f"loaded by no shard: {file}" for file in tracked - loads.keys()]
    problems += [f"loaded but not tracked by Git: {file}" for file in loads.keys() - tracked]
    for shard, receipt in receipts.items():
        if receipt["commit"] != commit:
            problems.append(f"{shard} tested another commit: {receipt['commit']}")
        if not receipt["executed"]:
            problems.append(f"{shard} ran no tests")
    if problems:
        shown = "\n".join(sorted(problems)[:40])
        raise CoverageContractError(f"{len(problems)} mismatches between unit shards\n{shown}")
    return len(runs)


@cache
def line_count(file: str) -> int:
    """Python runs an empty file as one line."""
    return len(Path(file).read_bytes().splitlines()) or 1


def merge_coverage(shards: list[Path], config: Path, report: Path) -> None:
    """Merge the shards, but refuse lines that a file does not have.

    A tracer that mixes up greenlets files the lines of one module under another.
    """
    coverage = Coverage(
        data_file=str(report.parent / ".coverage"),
        config_file=str(config),
    )
    for shard in shards:
        data = CoverageData(basename=str(shard / "coverage.db"))
        data.read()
        if not data.measured_files():
            raise CoverageContractError(f"empty or missing coverage in {shard.name}")
        for file in data.measured_files():
            last = max(data.lines(file) or [0])
            if last > line_count(file):
                raise CoverageContractError(
                    f"{shard.name} measured line {last} of {file}, which has {line_count(file)}. "
                    "Either coverage did not use its sysmon core (check quality/shard.coveragerc "
                    "and the shard's log for no-sysmon) or a test ran other code under this name."
                )
        coverage.get_data().update(data)
    coverage.save()
    coverage.json_report(outfile=str(report))


def combine(artifacts: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    baseline = repo / "backend/quality/coverage-baseline.json"
    provenance = resolve_provenance(baseline_source_commit(baseline, "backend"), repo)
    check_update(baseline, repo)
    shards = [artifacts / f"backend-unit-{n + 1}" for n in range(SHARDS["backend"])]
    count = verified_test_count(shards, provenance.head_sha, repo / "backend")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        merge_coverage(shards, repo / "backend/quality/shard.coveragerc", report)
        metrics = check_backend(baseline, report)
        verify_provenance(provenance, repo)
        hand_over(metrics)
        lines = metrics["line"]
        print(
            f"{count} distinct tests accounted for; line coverage {lines.percent:.2f}% "
            f"({lines.covered}/{lines.total})"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("artifacts", type=Path)
    try:
        combine(parser.parse_args().artifacts)
    except CoverageContractError as error:
        announce(str(error))
        raise SystemExit(str(error)) from error
