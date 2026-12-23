"""Cancel-deferred DB steps."""

from __future__ import annotations

import asyncio

import pytest

from app.services.cancel_deferred import finish_then_cancel


async def test_cancel_waits_for_the_step_in_flight_then_propagates() -> None:
    started, release, log = asyncio.Event(), asyncio.Event(), []

    async def step() -> str:
        started.set()
        await release.wait()
        log.append("finished")
        return "done"

    task = asyncio.create_task(finish_then_cancel(step()))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0.01)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert log == ["finished"]


async def test_step_result_and_failure_pass_through() -> None:
    async def ok() -> int:
        return 7

    async def boom() -> None:
        raise ValueError("x")

    assert await finish_then_cancel(ok()) == 7
    with pytest.raises(ValueError, match="x"):
        await finish_then_cancel(boom())
