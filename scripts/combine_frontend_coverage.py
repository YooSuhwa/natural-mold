"""Merge the Vitest shards, prove every test file ran once and enforce the existing floor."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from check_coverage_baseline import (
    CoverageContractError,
    baseline_source_commit,
    check_frontend,
    check_update,
    hand_over,
)
from ci_failure_output import announce
from project_gate_toolchain import resolve_provenance, verify_provenance
from run_coverage_gate import FRONTEND_COVERAGE_DIRECTORY, SHARDS

TEST_FILE = re.compile(r"(?!e2e/|e2e-demo/).+\.(?:test|spec)\.[cm]?[jt]sx?")


def require_every_shard(blobs: Path, commit: str) -> None:
    expected = {f"{commit}-{number}.json" for number in range(1, SHARDS["frontend"] + 1)}
    found = {path.name for path in blobs.iterdir()}
    if found != expected:
        raise CoverageContractError(
            f"missing Vitest shards: {sorted(expected - found)}; "
            f"unexpected: {sorted(found - expected)}"
        )


def tracked_tests(frontend: Path) -> set[str]:
    listed = subprocess.check_output(["git", "ls-files", "-z"], cwd=frontend, text=True)
    return {name for name in listed.split("\0") if TEST_FILE.fullmatch(name)}


def verified_test_count(report: Path, frontend: Path) -> int:
    data = json.loads(report.read_text())
    runs = Counter(
        Path(file["name"]).relative_to(frontend).as_posix() for file in data["testResults"]
    )
    tracked = tracked_tests(frontend)
    problems = [f"run {count} times: {name}" for name, count in runs.items() if count > 1]
    problems += [f"never run: {name}" for name in tracked - runs.keys()]
    problems += [f"run but not tracked by Git: {name}" for name in runs.keys() - tracked]
    problems += [
        f"no tests in {file['name']}"
        for file in data["testResults"]
        if not file["assertionResults"]
    ]
    if not data["success"]:
        problems.append("the merged report contains a failure")
    if problems:
        shown = "\n".join(sorted(problems)[:40])
        raise CoverageContractError(f"{len(problems)} problems in the Vitest shards\n{shown}")
    return data["numTotalTests"]


def combine(blobs: Path, report: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    frontend = repo / "frontend"
    baseline = frontend / "quality/coverage-baseline.json"
    provenance = resolve_provenance(baseline_source_commit(baseline, "frontend"), repo)
    check_update(baseline, repo)
    require_every_shard(blobs, provenance.head_sha)
    bun = shutil.which("bun")
    if bun is None:
        raise RuntimeError("bun is required for frontend coverage")
    with tempfile.TemporaryDirectory() as tmp:
        merged = subprocess.run(
            [
                bun,
                "run",
                "vitest",
                "--run",
                "--coverage",
                f"--merge-reports={blobs.resolve()}",
                "--reporter=json",
                f"--outputFile.json={report.resolve()}",
            ],
            cwd=frontend,
            env={**os.environ, FRONTEND_COVERAGE_DIRECTORY: tmp},
            check=False,
        )
        count = verified_test_count(report, frontend)
        if merged.returncode:
            raise CoverageContractError(f"merging ended with exit code {merged.returncode}")
        metrics = check_frontend(baseline, Path(tmp) / "coverage-summary.json")
        verify_provenance(provenance, repo)
        hand_over(metrics)
        lines = metrics["lines"]
        print(
            f"{count} tests accounted for; line coverage {lines.percent:.2f}% "
            f"({lines.covered}/{lines.total})"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("blobs", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        combine(args.blobs, args.report)
    except CoverageContractError as error:
        announce(str(error))
        raise SystemExit(str(error)) from error
