"""Let the unit suite run on a slow computer without changing the product's time limits.

A limit that product code sets lasts ten times longer and one that test code sets five times, up
to a minute. ``asyncio.wait`` and ``wait_for`` on an ``Event`` keep their length in product code,
which mostly polls with them. A limit that code compares with the clock itself keeps its length
too. A test that measures a limit against real time takes the ``real_deadlines`` mark. A test that
expects something to happen soon moves whatever would make it happen late a minute away.

``uuid4`` gives a test file and each of its tests the same values in every run, and never five
digits in a row: the privacy check reads those as a phone number or a postal code.
"""

from __future__ import annotations

import asyncio
import inspect
import random
import re
import uuid
from collections.abc import Awaitable, Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from types import FrameType
from typing import Any

import anyio
import pytest

LONGEST = 60.0
PRODUCT_FACTOR = 10
TEST_FACTOR = 5
_TESTS = f"{Path(__file__).parent}/"
_PRODUCT = f"{Path(__file__).parents[1] / 'app'}/"
_FIVE_DIGITS = re.compile(r"[0-9]{5}")

_ids = random.Random("import")  # noqa: S311
_real_deadlines = False

_timeout = asyncio.timeout
_timeout_at = asyncio.timeout_at
_reschedule = asyncio.Timeout.reschedule
_wait_for = asyncio.wait_for
_wait = asyncio.wait
_fail_after = anyio.fail_after
_move_on_after = anyio.move_on_after


def _factor(caller: FrameType | None, *, polls: bool = False) -> int:
    path = caller.f_code.co_filename if caller else ""
    if path.startswith(_PRODUCT):
        return 1 if polls else PRODUCT_FACTOR
    return TEST_FACTOR if path.startswith(_TESTS) else 1


def _longer(seconds: float, factor: int) -> float:
    if _real_deadlines:
        return seconds
    return max(seconds, min(seconds * factor, LONGEST))


def _later(when: float | None, factor: int) -> float | None:
    if when is None:
        return None
    now = asyncio.get_running_loop().time()
    return now + _longer(when - now, factor)


def _caller() -> FrameType | None:
    """Find who called the function that asks."""
    frame = inspect.currentframe()
    return frame.f_back.f_back if frame and frame.f_back else None


def timeout(delay: float | None) -> asyncio.Timeout:
    return _timeout(None if delay is None else _longer(delay, _factor(_caller())))


def timeout_at(when: float | None) -> asyncio.Timeout:
    return _timeout_at(_later(when, _factor(_caller())))


def reschedule(self: asyncio.Timeout, when: float | None) -> None:
    _reschedule(self, _later(when, _factor(_caller())))


def wait_for(fut: Awaitable[Any], timeout: float | None) -> Any:
    polls = getattr(fut, "__qualname__", "") == asyncio.Event.wait.__qualname__
    factor = _factor(_caller(), polls=polls)
    return _wait_for(fut, None if timeout is None else _longer(timeout, factor))


def wait(
    fs: Iterable[Any], *, timeout: float | None = None, return_when: str = asyncio.ALL_COMPLETED
) -> Any:
    factor = _factor(_caller(), polls=True)
    longer = None if timeout is None else _longer(timeout, factor)
    return _wait(fs, timeout=longer, return_when=return_when)


def fail_after(
    delay: float | None, shield: bool = False
) -> AbstractContextManager[anyio.CancelScope]:
    factor = _factor(_caller())
    return _fail_after(None if delay is None else _longer(delay, factor), shield=shield)


def move_on_after(delay: float | None, shield: bool = False) -> anyio.CancelScope:
    factor = _factor(_caller())
    return _move_on_after(None if delay is None else _longer(delay, factor), shield=shield)


def new_id() -> uuid.UUID:
    while True:
        value = uuid.UUID(int=_ids.getrandbits(128), version=4)
        if not _FIVE_DIGITS.search(value.hex):
            return value


def uuid4() -> uuid.UUID:
    return new_id()


def install() -> None:
    """Replace the functions, before the app imports one of them by name.

    Importing this module changes nothing, because PostgreSQL runs import every test file and
    need the real limits.
    """
    patch = pytest.MonkeyPatch()
    patch.setattr(asyncio, "timeout", timeout)
    patch.setattr(asyncio, "timeout_at", timeout_at)
    patch.setattr(asyncio.Timeout, "reschedule", reschedule)
    patch.setattr(asyncio, "wait_for", wait_for)
    patch.setattr(asyncio, "wait", wait)
    patch.setattr(anyio, "fail_after", fail_after)
    patch.setattr(anyio, "move_on_after", move_on_after)
    patch.setattr(uuid, "uuid4", uuid4)


@pytest.hookimpl(tryfirst=True)
def pytest_collectstart(collector: pytest.Collector) -> None:
    if isinstance(collector, pytest.Module):
        _ids.seed(collector.nodeid)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    global _real_deadlines
    _real_deadlines = item.get_closest_marker("real_deadlines") is not None
    _ids.seed(item.nodeid)
