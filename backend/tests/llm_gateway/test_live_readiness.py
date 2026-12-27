"""Readiness follows the local services, including failures during startup."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from tests.llm_gateway.live import until_ready


def _starting() -> AsyncMock:
    process = AsyncMock(spec=asyncio.subprocess.Process)
    process.wait.side_effect = asyncio.Event().wait
    return process


async def test_startup_waits_for_both_health_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    healthy: set[str] = set()
    statuses = iter([None, 503, 200])

    async def probe(request: httpx.Request) -> httpx.Response:
        code = next(statuses) if request.url.host == "authz" else 200
        if code is None:
            raise httpx.ConnectError("not listening yet")
        if code == 200:
            healthy.add(request.url.host)
        return httpx.Response(code)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: httpx.MockTransport(probe))
    await until_ready(
        ("llm-authz", _starting(), "http://authz/readyz"),
        ("agentgateway", _starting(), "http://gateway/healthz/ready"),
    )
    assert healthy == {"authz", "gateway"}


async def test_startup_reports_early_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = asyncio.Event()

    async def probe(request: httpx.Request) -> httpx.Response:
        if request.url.host == "authz":
            waiting.set()
            await asyncio.Event().wait()
        return httpx.Response(200)

    async def exit_early() -> int:
        await waiting.wait()
        return 23

    gateway = _starting()
    gateway.wait.side_effect = exit_early
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: httpx.MockTransport(probe))
    with pytest.raises(RuntimeError, match=r"agentgateway.*exit code 23"):
        await until_ready(
            ("llm-authz", _starting(), "http://authz/readyz"),
            ("agentgateway", gateway, "http://gateway/healthz/ready"),
        )
