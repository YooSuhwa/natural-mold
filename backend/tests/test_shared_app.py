"""Clients and tests share the routes of one application, never what they change on it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.authz.runtime import get_authz
from app.dependencies import get_org_context
from app.main import app as product_app
from tests.shared_app import SharedApp

type Overrides = dict[Callable[..., Any], Callable[..., Any]]


async def test_overlapping_requests_and_the_work_they_leave_keep_their_overrides() -> None:
    both_inside, both_answered = asyncio.Barrier(2), asyncio.Event()

    async def overrides_after_the_answer() -> Overrides:
        await both_answered.wait()
        return dict(product_app.dependency_overrides)

    async def ask(caller: str) -> tuple[Overrides, asyncio.Task[Overrides]]:
        app, authz, left_running = SharedApp(), AsyncMock(), []

        async def org_context() -> str:
            left_running.append(asyncio.create_task(overrides_after_the_answer()))
            await both_inside.wait()
            return caller

        app.dependency_overrides[get_org_context] = org_context
        app.dependency_overrides[get_authz] = lambda: authz
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/agents/creation-access")
        assert response.status_code == 204, response.text
        assert not product_app.dependency_overrides
        authz.require_cap.assert_awaited_once_with(caller, "cap_create_agent", legacy=True)
        return app.dependency_overrides, left_running[0]

    async with asyncio.timeout(30):
        answers = await asyncio.gather(ask("first"), ask("second"))
        both_answered.set()
        for own, seen_later in answers:
            assert await seen_later == own


@pytest.mark.parametrize("turn", ["first", "second"])
def test_a_test_sees_nothing_that_another_one_changed(test_app: FastAPI, turn: str) -> None:
    for app in (test_app, product_app):
        assert get_authz not in app.dependency_overrides
        assert "changed_by" not in app.state
        assert "/changed" not in {getattr(route, "path", "") for route in app.routes}
    test_app.dependency_overrides[get_authz] = AsyncMock()
    test_app.state.changed_by = turn
    test_app.add_api_route("/changed", AsyncMock())
