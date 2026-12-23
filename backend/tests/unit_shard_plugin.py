"""Partition the normal pytest collection and verify what xdist actually ran."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from ci_failure_output import announce, describe_failure  # noqa: E402

from tests import quarantine  # noqa: E402


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--unit-shard", type=int, choices=(1, 2, 3, 4))
    parser.addoption("--unit-receipt", type=Path)


def pytest_configure(config: pytest.Config) -> None:
    """Register the shard, and hide the files of its main process from the tests."""
    shard: int = config.getoption("--unit-shard")
    receipt: Path = config.getoption("--unit-receipt")
    if not shard or not receipt:
        raise pytest.UsageError("unit shard and receipt are required")
    if hasattr(config, "workerinput"):
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        os.environ.pop("MOLDY_UNIT_TIMINGS", None)
    config.pluginmanager.register(UnitShard(shard, receipt))


class UnitShard:
    def __init__(self, shard: int, receipt: Path) -> None:
        self.index = shard - 1
        self.receipt = receipt
        self.collection = receipt.with_suffix(".collection")
        self.finished: list[str] = []
        self.timings: dict[str, dict[str, tuple[str, int, str]]] = {}
        self.terminal: pytest.TerminalReporter | None = None
        self.failed = False

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self.terminal = session.config.pluginmanager.get_plugin("terminalreporter")

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        collected = sorted(item.nodeid for item in items)
        items[:] = [
            item
            for item in items
            if hashlib.sha256(item.nodeid.split("::", 1)[0].encode()).digest()[-1] % 4 == self.index
        ]
        if os.getenv("PYTEST_XDIST_WORKER", "master") in {"gw0", "master"}:
            self.collection.write_text(
                json.dumps(
                    {
                        "collected": collected,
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
        self.show_failure(report)
        if self.terminal and (outcome := quarantine.outcome(report)):
            self.terminal.write_line(f"\n{outcome}")

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self.show_failure(report)

    def show_failure(self, report: pytest.TestReport | pytest.CollectReport) -> None:
        if report.failed and self.terminal:
            failure = describe_failure(report.nodeid, report.longrepr)
            self.terminal.write_line(f"\n{failure}")
            if not self.failed:
                announce(failure, self.terminal.write_line)
            self.failed = True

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
                    "collected": expected["collected"],
                    "executed": sorted(self.finished),
                }
            )
        )
