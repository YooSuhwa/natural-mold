"""Partition the normal pytest collection and verify what xdist actually ran."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.ci_assignment import load_plan, shard_index


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--unit-shard", type=int, choices=(1, 2, 3, 4))
    parser.addoption("--unit-receipt", type=Path)


def pytest_configure(config: pytest.Config) -> None:
    shard: int = config.getoption("--unit-shard")
    receipt: Path = config.getoption("--unit-receipt")
    if not shard or not receipt:
        raise pytest.UsageError("unit shard and receipt are required")
    config.pluginmanager.register(UnitShard(shard, receipt))


class UnitShard:
    def __init__(self, shard: int, receipt: Path) -> None:
        self.index = shard - 1
        self.receipt = receipt
        self.collection = receipt.with_suffix(".collection")
        self.finished: list[str] = []
        self.timings: dict[str, dict[str, tuple[str, int, str]]] = {}

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        universe = "\n".join(sorted(item.nodeid for item in items))
        assignment, files = load_plan("unit")
        items[:] = [item for item in items if shard_index(item.nodeid, files, -1) == self.index]
        if os.getenv("PYTEST_XDIST_WORKER", "master") in {"gw0", "master"}:
            self.collection.write_text(
                json.dumps(
                    {
                        "collection_sha256": hashlib.sha256(universe.encode()).hexdigest(),
                        "assignment_sha256": assignment,
                        "selected": sorted(item.nodeid for item in items),
                    }
                )
            )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        phases = self.timings.setdefault(report.nodeid, {})
        if report.when in phases:
            raise pytest.UsageError("Duplicate phase in unit shard")
        phases[report.when] = (
            getattr(report, "worker_id", "master"),
            round(report.duration * 1_000_000_000),
            report.outcome,
        )
        if report.when == "teardown":
            self.finished.append(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if hasattr(session.config, "workerinput") or (exitstatus and not self.collection.exists()):
            return
        expected = json.loads(self.collection.read_text())
        timing_path = os.environ.get("MOLDY_UNIT_TIMINGS")
        if timing_path:
            with Path(timing_path).open("x") as output:
                json.dump(
                    {
                        "selected": expected["selected"],
                        "finished": self.finished,
                        "phases": self.timings,
                    },
                    output,
                )
        if exitstatus:
            return
        if not self.finished or sorted(self.finished) != expected["selected"]:
            raise pytest.UsageError("Executed unit tests differ from the shard selection")
        self.receipt.write_text(
            json.dumps(
                {
                    "collection_sha256": expected["collection_sha256"],
                    "assignment_sha256": expected["assignment_sha256"],
                    "executed": sorted(self.finished),
                }
            )
        )
