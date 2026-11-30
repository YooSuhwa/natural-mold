"""Partition the normal pytest collection and verify what xdist actually ran."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--unit-shard", type=int, choices=(1, 2))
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

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        # Run after pytest's marker filter, so integration tests keep their own lane.
        universe = "\n".join(sorted(item.nodeid for item in items))
        # Group by module. The last digest byte split the measured module times
        # 943s / 966s across 1,343 modules; new modules map automatically.
        items[:] = [
            item
            for item in items
            if hashlib.sha256(item.nodeid.split("::", 1)[0].encode()).digest()[-1] % 2 == self.index
        ]
        if os.getenv("PYTEST_XDIST_WORKER", "master") in {"gw0", "master"}:
            self.collection.write_text(
                json.dumps(
                    {
                        "collection_sha256": hashlib.sha256(universe.encode()).hexdigest(),
                        "selected": sorted(item.nodeid for item in items),
                    }
                )
            )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "teardown":
            self.finished.append(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus or hasattr(session.config, "workerinput"):
            return
        expected = json.loads(self.collection.read_text())
        if not self.finished or sorted(self.finished) != expected["selected"]:
            raise pytest.UsageError("Executed unit tests differ from the shard selection")
        self.receipt.write_text(
            json.dumps(
                {
                    "collection_sha256": expected["collection_sha256"],
                    "executed": sorted(self.finished),
                }
            )
        )
