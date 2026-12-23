"""The unit suite's longer time limits and repeatable ids (tests/time_limits.py)."""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path
from typing import Any

import anyio
import pytest

from app.security import stream_session
from tests import time_limits

BACKEND = Path(__file__).parents[1]
IMPORT_ID = uuid.uuid4()
NOW = 1000.0


@pytest.fixture
async def stopped_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: NOW)


def _call(folder: str, expression: str, **names: Any) -> Any:
    """Evaluate an expression as if a file in that folder contained it.

    CI reads every file of the app that coverage saw, so the file has to exist.
    """
    code = compile(expression, str(BACKEND / folder / "__init__.py"), "eval")
    return eval(code, {"asyncio": asyncio, "anyio": anyio, "NOW": NOW, **names})  # noqa: S307


def _seconds(limit: Any) -> float:
    if isinstance(limit, asyncio.Timeout):
        when = limit.when()
        assert when is not None
        return when - NOW
    with limit as scope:
        return scope.deadline - NOW


@pytest.mark.parametrize(
    ("folder", "seconds", "expected"),
    [("app", 2, 20), ("tests", 2, 10), ("app", 30, 60), ("tests", 90, 90), ("scripts", 2, 2)],
)
@pytest.mark.parametrize(
    "limit",
    [
        "asyncio.timeout({})",
        "asyncio.timeout_at(NOW + {})",
        "anyio.fail_after({})",
        "anyio.move_on_after({})",
    ],
)
async def test_a_short_limit_lasts_longer_up_to_a_minute(
    stopped_clock: None, limit: str, folder: str, seconds: int, expected: int
) -> None:
    assert _seconds(_call(folder, limit.format(seconds))) == expected


@pytest.mark.parametrize(("folder", "expected"), [("app", 20), ("tests", 10)])
async def test_a_limit_set_again_lasts_longer_too(
    stopped_clock: None, folder: str, expected: int
) -> None:
    async with asyncio.timeout(None) as limit:
        _call(folder, "limit.reschedule(NOW + 2)", limit=limit)
        assert _seconds(limit) == expected
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("folder", "expression", "expected"),
    [
        ("app", "asyncio.wait_for(work, 2)", 20),
        ("tests", "asyncio.wait_for(work, 2)", 10),
        ("app", "asyncio.wait_for(asyncio.Event().wait(), 2)", 2),
        ("tests", "asyncio.wait_for(asyncio.Event().wait(), 2)", 10),
        ("app", "asyncio.wait([work], timeout=2)", 2),
        ("tests", "asyncio.wait([work], timeout=2)", 10),
    ],
)
async def test_a_wait_lasts_longer_unless_product_code_polls_with_it(
    monkeypatch: pytest.MonkeyPatch, folder: str, expression: str, expected: int
) -> None:
    waits = []

    def record(work: Any, timeout: float, **_: Any) -> None:
        if asyncio.iscoroutine(work):
            work.close()
        waits.append(timeout)

    monkeypatch.setattr(time_limits, "_wait_for", record)
    monkeypatch.setattr(time_limits, "_wait", record)
    _call(folder, expression, work=asyncio.get_running_loop().create_future())
    assert waits == [expected]


@pytest.mark.real_deadlines
async def test_a_test_of_a_limit_gets_its_real_length(stopped_clock: None) -> None:
    assert _seconds(_call("app", "asyncio.timeout(2)")) == 2
    assert _seconds(_call("tests", "anyio.fail_after(2)")) == 2


def test_product_code_that_imports_a_limit_by_name_gets_the_longer_one() -> None:
    assert stream_session.fail_after is time_limits.fail_after


def test_a_test_gets_the_same_ids_every_time(request: pytest.FixtureRequest) -> None:
    ids = []
    for _ in range(2):
        time_limits.pytest_runtest_setup(request.node)
        ids.append([uuid.uuid4() for _ in range(2000)])
    assert ids[0] == ids[1]
    assert len(set(ids[0])) == 2000
    assert not [value for value in ids[0] if re.search(r"\d{5}", value.hex)]


def test_an_id_made_during_import_does_not_depend_on_other_files(
    request: pytest.FixtureRequest,
) -> None:
    module = request.node.getparent(pytest.Module)
    time_limits.pytest_collectstart(module)
    assert uuid.uuid4() == IMPORT_ID


def test_a_stuck_test_is_cut_only_after_the_longest_limit(pytestconfig: pytest.Config) -> None:
    assert float(pytestconfig.getini("timeout")) > 2 * time_limits.LONGEST
