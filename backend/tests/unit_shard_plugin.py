"""Load only this shard's test files and verify what xdist actually ran.

No shard sees the whole suite, so each receipt names the files that the shard loaded and
``scripts/combine_backend_coverage.py`` compares all receipts with the test files in Git.
"""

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
    config.pluginmanager.register(UnitShard(shard, receipt, config.rootpath))


class UnitShard:
    def __init__(self, shard: int, receipt: Path, root: Path) -> None:
        self.index = shard - 1
        self.root = root
        self.files: list[str] = []
        self.receipt = receipt
        self.collection = receipt.with_suffix(".collection")
        self.finished: list[str] = []
        self.timings: dict[str, dict[str, tuple[str, int, str]]] = {}
        self.terminal: pytest.TerminalReporter | None = None
        self.failed = False

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self.terminal = session.config.pluginmanager.get_plugin("terminalreporter")

    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        """Leave out the files of other shards before Python imports them."""
        if collection_path.suffix != ".py":
            return None
        digest = hashlib.sha256(self.name(collection_path).encode()).digest()
        return None if digest[-1] % 4 == self.index else True

    def pytest_pycollect_makemodule(self, module_path: Path) -> None:
        self.files.append(self.name(module_path))

    def name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        if os.getenv("PYTEST_XDIST_WORKER", "master") in {"gw0", "master"}:
            self.collection.write_text(
                json.dumps(
                    {
                        "files": sorted(self.files),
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
                    "files": expected["files"],
                    "executed": sorted(self.finished),
                }
            )
        )
