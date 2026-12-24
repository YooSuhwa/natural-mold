"""Run every test in rounds that differ in their ids, and stop when the time is up.

A round is a parameter of the test, so it is part of the name from which ``time_limits.py`` makes
the ids. All tests get their first round before any test gets its second.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from typing import cast

import pytest

TIME_IS_UP = "the time for repeating tests is up"
_left: Counter[str] = Counter()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--rounds", type=int, default=10)
    parser.addoption("--until", type=float, default=float("inf"), help="time.time() of the end")


def pytest_configure() -> None:
    """Hide the summary of the CI job, as the unit shards do: some tests write to it."""
    os.environ.pop("GITHUB_STEP_SUMMARY", None)


@pytest.fixture
def repeat_round(request: pytest.FixtureRequest) -> int:
    return request.param


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    rounds = range(1, metafunc.config.getoption("--rounds") + 1)
    metafunc.fixturenames.append("repeat_round")
    metafunc.parametrize("repeat_round", rounds, indirect=True, ids=lambda n: f"round{n}")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Function]) -> None:
    items.sort(key=lambda item: cast("int", item.callspec.params["repeat_round"]))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    if time.time() > item.config.getoption("--until"):
        pytest.skip(TIME_IS_UP)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.skipped and TIME_IS_UP in str(report.longrepr):
        _left[report.nodeid.partition("[")[0]] += 1


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if _left:
        terminalreporter.write_line("시간이 다 돼 멈췄습니다. 끝까지 반복하지 못한 테스트입니다.")
        for name, runs in sorted(_left.items()):
            terminalreporter.write_line(f"  {name} ({runs}번 남음)")
