"""Project private runner receipts into a bounded, parameter-free timing artifact."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def require(valid: bool) -> None:
    if not valid:
        raise ValueError("Inconsistent timing evidence")


def duration(value: int) -> int:
    require(type(value) is int and 0 <= value <= 86_400_000_000_000)
    return value


def unit_rows(data: dict[str, Any], passed: bool) -> dict[str, Any]:
    rows = {}
    for node, phases in data["phases"].items():
        require(bool(phases) and set(phases) <= {"setup", "call", "teardown"})
        times = {}
        failed = []
        workers = set()
        for phase, (worker, ns, outcome) in phases.items():
            require(re.fullmatch(r"gw[0-9]+|master", worker) is not None)
            workers.add(worker)
            times[phase] = duration(ns)
            require(outcome in {"failed", "passed", "skipped"})
            if outcome == "failed":
                failed.append(phase)
        require(len(workers) == 1)
        if passed:
            require(not failed and "setup" in phases and "teardown" in phases)
            require("call" in phases or phases["setup"][2] == "skipped")
        rows[node] = {
            "ns": sum(times.values()),
            "phases_ns": times,
            "worker": workers.pop(),
            "failed": failed,
        }
    require(set(rows) <= set(data["selected"]))
    if passed:
        require(sorted(rows) == sorted(data["finished"]) == sorted(data["selected"]))
    return rows


def postgres_rows(data: dict[str, Any], passed: bool) -> dict[str, Any]:
    from postgres_manifest_io import cleanup_receipt_succeeded

    (scenario,) = data["scenarios"]
    require(cleanup_receipt_succeeded(scenario))
    receipt = scenario["test_receipt"]
    progress = receipt["progress"]
    elapsed = progress["node_elapsed_ns"]
    require(sorted(elapsed) == sorted(progress["completed_node_ids"]))
    if passed:
        require(data["status"] == "passed" and not receipt["failed_node_ids"])
        require(
            sorted(elapsed)
            == sorted(receipt["executed_node_ids"])
            == sorted(receipt["selected_node_ids"])
        )
    failed = set(receipt["failed_node_ids"])
    rows = {
        node: {"ns": duration(ns), "failed": ["test"] if node in failed else []}
        for node, ns in elapsed.items()
    }
    active = progress["active_node_id"]
    if not passed and active and active not in rows:
        phase = progress["active_phase"]
        require(phase in {"setup", "call", "teardown", "start", "finish"})
        rows[active] = {"ns": None, "failed": [phase]}
    return rows


def frontend_rows(data: dict[str, Any], passed: bool) -> dict[str, Any]:
    rows = {}
    for file in data["testResults"]:
        path = (
            Path(file["name"])
            .relative_to(Path(__file__).resolve().parents[1] / "frontend")
            .as_posix()
        )
        for index, test in enumerate(file["assertionResults"]):
            node = f"{path}::{index}::{test['fullName']}"
            require(node not in rows)
            failed = test["status"] == "failed"
            require(not passed or not failed)
            rows[node] = {
                "ns": duration(round(test.get("duration", 0) * 1_000_000)),
                "failed": ["test"] if failed else [],
            }
    require(len(rows) == data["numTotalTests"])
    return rows


def project(rows: dict[str, Any], lane: str, passed: bool, attempt: int) -> dict[str, Any]:
    files: dict[str, int] = {}
    tests = {}
    require(attempt > 0 and bool(rows))
    for node, row in rows.items():
        file = digest(node.split("::", 1)[0])
        files[file] = files.get(file, 0) + (row["ns"] or 0)
        tests[digest(node)] = {"file": file, **row}
    require(len(tests) == len(rows))
    print(f"{lane}: {len(tests)} test timings in {len(files)} files")
    return {
        "schema": 1,
        "lane": lane,
        "attempt": attempt,
        "passed": passed,
        "files_ns": files,
        "tests": tests,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    readers = {"unit": unit_rows, "postgres": postgres_rows, "frontend": frontend_rows}
    parser.add_argument("lane", choices=readers)
    parser.add_argument("outcome", choices=("success", "failure"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    passed = args.outcome == "success"
    data = json.loads(args.source.read_text())
    rows = readers[args.lane](data, passed)
    payload = project(rows, args.lane, passed, int(os.environ["GITHUB_RUN_ATTEMPT"]))
    with args.output.open("x") as stream:
        json.dump(payload, stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
