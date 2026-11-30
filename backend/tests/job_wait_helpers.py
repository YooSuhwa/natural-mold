"""Tell a test when a request has started waiting for its job.

The in-memory test database is one shared connection: a test that reads it while a request
is still writing would end the request's transaction. Tests wait for this signal instead.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.jobs import service


def waiting_for_job(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    entered = asyncio.Event()
    real = service.wait_job

    async def wait_job(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(service, "wait_job", wait_job)
    return entered
