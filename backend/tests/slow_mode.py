"""Make the unit suite slow on purpose: a test that fails now and then fails here every night.

``pytest -p tests.slow_mode --slow=delays`` lets every SQL statement, checkpoint and privacy check
of a test answer late, and mixes in ids that look like a postal code or a phone number.

``--slow=pauses`` stops the event loop for three seconds right after a test or the code it runs
starts a time limit. A test runs once for every line that starts one, so that a run has a single
pause. Evenly slow answers never use up a short limit; a busy computer does.
"""

from __future__ import annotations

import asyncio
import os
import random
import sys
import time
import uuid
from asyncio import base_events, futures
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from _pytest.runner import runtestprotocol

BACKEND = Path(__file__).resolve().parents[1]
HELPERS = {"tests/slow_mode.py", "tests/time_limits.py"}
SQL_SECONDS = (0.006, 0.025)
CHECKPOINT_SECONDS = 0.15
PRIVACY_CHECK_SECONDS = 0.2
PAUSE_SECONDS = 3.0
END_OF_A_SLEEP = vars(futures)["_set_result_unless_cancelled"]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--slow", choices=("delays", "pauses"), default="delays")
    parser.addoption("--slow-seed", type=int, default=0, help="other delays and other ids")


def pytest_configure(config: pytest.Config) -> None:
    """Hide the summary of the CI job, as the unit shards do: some tests write to it."""
    os.environ.pop("GITHUB_STEP_SUMMARY", None)
    pauses = config.getoption("--slow") == "pauses"
    slow = Pauses() if pauses else Delays(config.getoption("--slow-seed"))
    config.pluginmanager.register(slow)


class Delays:
    """Answer late, while the other tasks of the test go on."""

    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.random = random.Random(seed)  # noqa: S311
        self.in_test = False

    def pytest_sessionstart(self) -> None:
        self.install(pytest.MonkeyPatch())

    def install(self, patch: pytest.MonkeyPatch) -> None:
        from langgraph.checkpoint.memory import InMemorySaver

        from app.conversation_gate import ingress
        from tests import time_limits
        from tests.sqlite_test_engine import UnitDriver

        patch.setattr(UnitDriver, "_execute", self.late_sql(UnitDriver._execute))
        patch.setattr(InMemorySaver, "aput", self.late_checkpoint(InMemorySaver.aput))
        patch.setattr(ingress, "detect", self.late_privacy_check(ingress.detect))
        patch.setattr(time_limits, "new_id", self.personal_looking_id(time_limits.new_id))

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        self.random.seed(f"{self.seed} {item.nodeid}")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, Any, Any]:
        self.in_test = True
        try:
            return (yield)
        finally:
            self.in_test = False
            again = f"-p tests.slow_mode --slow=delays --slow-seed={self.seed} '{item.nodeid}'"
            item.add_report_section("call", "slow", f"again: uv run pytest {again}")

    def late_sql(self, execute: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        """Wait on the way there and on the way back, as for a database on another computer."""

        async def late(driver: Any, function: Callable[..., Any], *args: Any, **names: Any) -> Any:
            if not self.in_test or function.__name__ not in {"execute", "executemany", "commit"}:
                return await execute(driver, function, *args, **names)
            one_way = self.random.uniform(*SQL_SECONDS) / 2

            def there_and_back(*args: Any, **names: Any) -> Any:
                time.sleep(one_way)
                try:
                    return function(*args, **names)
                finally:
                    time.sleep(one_way)

            return await execute(driver, there_and_back, *args, **names)

        return late

    def late_checkpoint(self, put: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def late(*args: Any, **names: Any) -> Any:
            if self.in_test:
                await asyncio.sleep(CHECKPOINT_SECONDS)
            return await put(*args, **names)

        return late

    def late_privacy_check(self, detect: Callable[..., Any]) -> Callable[..., Any]:
        def late(*args: Any, **names: Any) -> Any:
            if self.in_test:
                time.sleep(PRIVACY_CHECK_SECONDS)
            return detect(*args, **names)

        return late

    def personal_looking_id(self, new_id: Callable[[], uuid.UUID]) -> Callable[[], uuid.UUID]:
        """Change two of three ids into what the privacy check takes for personal data."""

        def personal() -> uuid.UUID:
            digits = new_id().hex
            postal_code = f"a{self.random.randrange(100, 630)}{self.random.randrange(100, 1000)}b"
            phone_number = f"1588{digits[12]}{self.random.randrange(1000):03}"
            return uuid.UUID(
                self.random.choice(
                    [
                        digits,
                        f"{digits[:4]}{postal_code}{digits[12:]}",
                        f"{digits[:8]}{phone_number}{digits[16:]}",
                    ]
                )
            )

        return personal


class Pauses:
    """Stop the event loop where a time limit starts, in every run of a test at another place."""

    def __init__(self) -> None:
        self.in_test = False
        self.had_a_pause: set[str] = set()
        self.pause: str | None = None
        self.places_left = False

    def pytest_sessionstart(self) -> None:
        call_at = base_events.BaseEventLoop.call_at

        def pausing(
            loop: asyncio.BaseEventLoop,
            when: float,
            callback: Callable[..., Any],
            *args: Any,
            **names: Any,
        ) -> asyncio.TimerHandle:
            timer = call_at(loop, when, callback, *args, **names)
            if self.in_test and callback is not END_OF_A_SLEEP:
                self.limit_started(loop, when - loop.time())
            return timer

        pytest.MonkeyPatch().setattr(base_events.BaseEventLoop, "call_at", pausing)

    def limit_started(self, loop: asyncio.AbstractEventLoop, seconds: float) -> None:
        place = _place()
        if place is None or place in self.had_a_pause:
            return
        if self.pause:
            self.places_left = True
            return
        self.had_a_pause.add(place)
        self.pause = f"stood still after {place} started a limit of {seconds:.2f} s"
        loop.call_soon(time.sleep, PAUSE_SECONDS)

    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> bool:
        item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
        self.had_a_pause.clear()
        self.places_left = True
        while self.places_left:
            self.pause, self.places_left = None, False
            item._report_sections.clear()
            runtestprotocol(item, nextitem=nextitem)
        item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
        return True

    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        """Give every run its own ids, because the app remembers those of the run before it."""
        from tests import time_limits

        time_limits._ids.seed(f"{item.nodeid} {len(self.had_a_pause)}")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, Any, Any]:
        self.in_test = True
        try:
            return (yield)
        finally:
            self.in_test = False
            if self.pause:
                again = f"-p tests.slow_mode --slow=pauses '{item.nodeid}'"
                text = f"{self.pause}\nagain: uv run pytest {again}"
                item.add_report_section("call", "slow", text)


def _place() -> str | None:
    """Find the line of the app or of a test that made the loop start this timer."""
    frame = sys._getframe(2)
    while frame:
        before, _, file = frame.f_code.co_filename.partition(f"{BACKEND}/")
        if not before and file.startswith(("app/", "tests/")) and file not in HELPERS:
            return f"{file}:{frame.f_lineno}"
        frame = frame.f_back
    return None
