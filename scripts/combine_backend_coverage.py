"""Verify the unit test receipts and enforce the existing floor on merged coverage."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections import Counter
from pathlib import Path

from coverage import Coverage, CoverageData

from check_coverage_baseline import (
    CoverageContractError,
    baseline_source_commit,
    check_backend,
)
from ci_failure_output import announce
from project_gate_toolchain import resolve_provenance, verify_provenance


def verified_test_count(shards: list[Path], commit: str) -> int:
    receipts = {shard.name: json.loads((shard / "receipt.json").read_text()) for shard in shards}
    runs = Counter(node for receipt in receipts.values() for node in receipt["executed"])
    problems = [f"run {count} times: {node}" for node, count in runs.items() if count > 1]
    for shard, receipt in receipts.items():
        collected = set(receipt["collected"])
        if receipt["commit"] != commit:
            problems.append(f"{shard} tested another commit: {receipt['commit']}")
        if not receipt["executed"]:
            problems.append(f"{shard} ran no tests")
        problems += [f"collected by {shard} but never run: {n}" for n in collected - runs.keys()]
        problems += [f"run but not collected by {shard}: {n}" for n in runs.keys() - collected]
    if problems:
        shown = "\n".join(sorted(problems)[:40])
        raise CoverageContractError(f"{len(problems)} mismatches between unit shards\n{shown}")
    return len(runs)


def merge_coverage(shards: list[Path], config: Path, report: Path) -> None:
    coverage = Coverage(
        data_file=str(report.parent / ".coverage"),
        config_file=str(config),
    )
    for shard in shards:
        data = CoverageData(basename=str(shard / "coverage.db"))
        data.read()
        if not data.measured_files():
            raise CoverageContractError(f"empty or missing coverage in {shard.name}")
        coverage.get_data().update(data)
    coverage.save()
    coverage.json_report(outfile=str(report))


def combine(artifacts: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    baseline = repo / "backend/quality/coverage-baseline.json"
    provenance = resolve_provenance(baseline_source_commit(baseline, "backend"), repo)
    shards = [artifacts / f"backend-unit-{n}" for n in (1, 2, 3, 4)]
    count = verified_test_count(shards, provenance.head_sha)
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        merge_coverage(shards, repo / "backend/quality/shard.coveragerc", report)
        metric = check_backend(baseline, report)["line"]
        verify_provenance(provenance, repo)
        print(f"{count} distinct tests accounted for; line coverage {metric.percent:.2f}%")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("artifacts", type=Path)
    try:
        combine(parser.parse_args().artifacts)
    except CoverageContractError as error:
        announce(str(error))
        raise SystemExit(str(error)) from error
