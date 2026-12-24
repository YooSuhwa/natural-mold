"""Make the unit suite slow on purpose: a test that fails now and then fails here every night.

``pytest -p tests.slow_mode --slow=delays`` lets every SQL statement, checkpoint and privacy check
of a test answer late, and mixes in ids that look like a postal code or a phone number.

``--slow=pauses`` stops the event loop for three seconds right after a test or the code it runs
starts a time limit. A limit that is over by then ends before anything else happens, even before
an answer that came in time. A test runs once for every line that starts a limit, so that a run has
a single pause. Evenly slow answers never use up a short limit; a busy computer does.
"""

from __future__ import annotations

import asyncio
import os
import random
import sys
import time
import uuid
from asyncio import base_events, futures, timeouts
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

BACKEND = Path(__file__).resolve().parents[1]
HELPERS = ("tests/slow_mode.py", "tests/time_limits.py")
TIMERS = {base_events.__file__, timeouts.__file__}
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
    def pytest_collectstart(self, collector: pytest.Collector) -> None:
        self.random.seed(f"{self.seed} {collector.nodeid}")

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
        self.running = False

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

            def stand_still() -> None:
                time.sleep(PAUSE_SECONDS)
                if when <= loop.time() and not timer.cancelled():
                    timer.cancel()
                    callback(*args)

            if self.in_test and callback is not END_OF_A_SLEEP and self.pauses_here(when, loop):
                loop.call_soon(stand_still)
            return timer

        pytest.MonkeyPatch().setattr(base_events.BaseEventLoop, "call_at", pausing)

    def pauses_here(self, when: float, loop: asyncio.AbstractEventLoop) -> bool:
        place = _place()
        if place in self.had_a_pause:
            return False
        if self.pause:
            self.places_left = True
            return False
        self.had_a_pause.add(place)
        seconds = when - loop.time()
        self.pause = f"stood still after {place} started a limit of {seconds:.2f} s"
        return True

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item, nextitem: pytest.Item | None
    ) -> bool | None:
        """Let pytest run the test once for every place, each time with a new time limit."""
        if self.running:
            return None
        self.had_a_pause.clear()
        self.running = self.places_left = True
        while self.places_left:
            self.pause, self.places_left = None, False
            item._report_sections.clear()
            item.ihook.pytest_runtest_protocol(item=item, nextitem=nextitem)
        self.running = False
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


def _place() -> str:
    """Find the line of the app or of a test that started this limit, or else of a library."""
    frame: FrameType | None = sys._getframe(3)
    library = ""
    while frame:
        file = frame.f_code.co_filename.removeprefix(f"{BACKEND}/")
        place = f"{file}:{frame.f_lineno}"
        if file.startswith(("app/", "tests/")) and file not in HELPERS:
            return place
        if not library and file not in TIMERS:
            library = place
        frame = frame.f_back
    return library
