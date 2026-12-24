"""The nightly run that is slow on purpose (tests/slow_mode.py)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text

from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.guardrails.detectors import detect
from tests import slow_mode
from tests.sqlite_test_engine import TestSession

SECONDS = 0.3
PAUSES = """
import sys
from pathlib import Path
import pytest
from tests import slow_mode
slow_mode.BACKEND = Path(sys.argv[1])
slow_mode.PAUSE_SECONDS = 0.5
options = ["-c", "pyproject.toml", "--rootdir", sys.argv[1], "-p", "no:cacheprovider", "-q"]
sys.exit(pytest.main([*options, "-p", "tests.slow_mode", "--slow=pauses", sys.argv[1]]))
"""
TRIAL = """
import asyncio
import os
import signal
from pathlib import Path
from tests import time_limits

RUNS = Path(__file__).with_name("runs.txt")


async def test_with_two_limits():
    with RUNS.open("a") as runs:
        runs.write(f"{time_limits.new_id()} {signal.getitimer(signal.ITIMER_REAL)[0]}\\n")
    try:
        async with asyncio.timeout(0.2):
            await asyncio.sleep(0.01)
    finally:
        for _ in range(3):
            async with asyncio.timeout(60):
                await asyncio.sleep(0.01)


async def test_with_an_answer_in_time():
    answer = asyncio.get_running_loop().create_future()
    async with asyncio.timeout(0.3):
        asyncio.get_running_loop().call_soon(answer.set_result, None)
        await answer


async def test_with_the_limit_of_a_library():
    await asyncio.create_task(asyncio.wait_for(asyncio.sleep(0.01), 0.4))


async def test_that_only_sleeps():
    assert "GITHUB_STEP_SUMMARY" not in os.environ
    await asyncio.sleep(0.01)
"""


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> slow_mode.Delays:
    delays = slow_mode.Delays(seed=1)
    delays.install(monkeypatch)
    delays.in_test = True
    return delays


async def _read() -> None:
    async with TestSession() as db:
        await db.execute(text("SELECT 1"))


async def _save_checkpoint() -> None:
    thread: RunnableConfig = {"configurable": {"thread_id": "slow", "checkpoint_ns": ""}}
    await InMemorySaver().aput(thread, empty_checkpoint(), {}, {})


async def _check_privacy() -> None:
    policy = GatePolicy(uuid.uuid4(), "enforce", prohibit_original=True)
    await inspect_text(policy, "The weather is pleasant today.")


@pytest.mark.parametrize(
    ("work", "name", "delay"),
    [
        (_read, "SQL_SECONDS", (SECONDS, SECONDS)),
        (_save_checkpoint, "CHECKPOINT_SECONDS", SECONDS),
        (_check_privacy, "PRIVACY_CHECK_SECONDS", SECONDS),
    ],
)
async def test_an_answer_comes_late(
    delays: slow_mode.Delays,
    monkeypatch: pytest.MonkeyPatch,
    work: Callable[[], Awaitable[None]],
    name: str,
    delay: object,
) -> None:
    monkeypatch.setattr(slow_mode, name, delay)
    started = time.monotonic()
    await work()
    assert time.monotonic() - started >= SECONDS


def test_two_of_three_ids_look_like_personal_data(delays: slow_mode.Delays) -> None:
    ids = [str(uuid.uuid4()) for _ in range(60)]
    looks = {tuple(found.entity for found in detect(id, ("common", "kr"))) for id in ids}
    assert looks == {(), ("POSTAL_CODE",), ("PHONE",)}


def test_a_file_that_loads_again_gets_the_same_ids(delays: slow_mode.Delays) -> None:
    def load(nodeid: str) -> float:
        delays.pytest_collectstart(cast("pytest.Collector", SimpleNamespace(nodeid=nodeid)))
        return delays.random.random()

    assert load("tests/test_a.py") == load("tests/test_a.py") != load("tests/test_b.py")


def test_the_loop_stands_still_once_for_every_limit(tmp_path: Path) -> None:
    trial = tmp_path / "tests/test_trial.py"
    trial.parent.mkdir()
    trial.write_text(TRIAL)

    run = subprocess.run(
        [sys.executable, "-c", PAUSES, str(tmp_path)],
        cwd=slow_mode.BACKEND,
        env={**os.environ, "GITHUB_STEP_SUMMARY": os.devnull},
        capture_output=True,
        text=True,
    )

    assert "3 failed, 2 passed" in run.stdout, run.stdout
    line = TRIAL.splitlines().index("        async with asyncio.timeout(0.2):") + 1
    assert run.stdout.count("stood still after") == 3
    assert f"stood still after tests/test_trial.py:{line} started a limit of 0.20 s" in run.stdout
    assert re.search(
        r"stood still after .*/asyncio/tasks\.py:\d+ started a limit of 0\.40 s", run.stdout
    )
    assert "--slow=pauses 'tests/test_trial.py::test_with_two_limits'" in run.stdout
    ids, seconds_left = zip(
        *(line.split() for line in trial.with_name("runs.txt").read_text().splitlines()),
        strict=True,
    )
    assert len(ids) == len(set(ids)) == 2
    assert all(float(seconds) > 290 for seconds in seconds_left)
