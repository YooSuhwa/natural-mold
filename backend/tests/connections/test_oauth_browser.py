"""Only the browser that starts an OAuth sign-in can finish it."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.connections.contracts import Completed
from app.credentials import registry
from app.credentials.definitions.google_workspace_oauth2 import InvalidGoogleGrant
from app.security.conversation_access_log import conversation_access_filter
from tests.authz.d04_support import seed_scope
from tests.connections import test_moldy_oauth as local
from tests.connections import test_profiles as remote
from tests.connections.fakes import DelegatedProvider
from tests.connections.test_profiles import demo
from tests.connections.test_provider_execution import enable_demo
from tests.connections.versions import connection_headers

__all__ = ["demo"]


@dataclass(frozen=True, slots=True)
class SignIn:
    callback: str
    exchange: AsyncMock

    async def start(self, browser: AsyncClient, label: str) -> dict[str, Any]:
        if self.callback == local.CALLBACK:
            return await local._start(browser, label=label)
        response = await browser.post(
            remote.START,
            json={**remote.REMOTE, "label": label},
            headers=await connection_headers(browser),
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def finish(self, browser: AsyncClient, started: dict[str, Any], **query: str) -> Response:
        query = query or {"code": "response"}
        return await browser.get(self.callback, params={"state": started["state"], **query})


@pytest.fixture(params=[local.CALLBACK, remote.CALLBACK], ids=["credential", "connection"])
async def sign_in(
    request: pytest.FixtureRequest,
    db: AsyncSession,
    demo: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> SignIn:
    await seed_scope(db)
    await enable_demo(db)
    exchange = AsyncMock()
    if request.param == local.CALLBACK:
        exchange.return_value = {"access_token": "access", "refresh_token": "refresh"}
        monkeypatch.setattr(registry.require(local.GOOGLE), "pre_authentication", exchange)
    else:
        exchange.return_value = Completed("account", "Calendar")
        monkeypatch.setattr(demo, "complete", exchange)
    return SignIn(request.param, exchange)


@pytest.fixture
async def other(test_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as browser:
        yield browser


@pytest.mark.parametrize("cookie", ["none", "own sign-in", "swapped value"])
async def test_another_browser_is_refused_and_the_first_one_still_finishes(
    sign_in: SignIn, client: AsyncClient, other: AsyncClient, cookie: str
) -> None:
    started = await sign_in.start(client, "Mine")
    path = f"/api/connections/{started['connection_id']}"
    before = (await client.get(path)).json()
    if cookie != "none":
        await sign_in.start(other, "Theirs")
    if cookie == "swapped value":
        for name, value in zip(list(client.cookies), list(other.cookies.values()), strict=True):
            other.cookies.set(name, value)
    for query in ({"code": "response"}, {"error": "access_denied"}):
        refused = await sign_in.finish(other, started, **query)
        assert refused.status_code == 400
        assert "연결을 시작한 브라우저인지 확인하지 못해" in refused.text
        assert "moldy.oauth.failed" in refused.text and started["connection_id"] in refused.text
    sign_in.exchange.assert_not_awaited()
    assert (await client.get(path)).json() == before
    finished = await sign_in.finish(client, started)
    assert finished.status_code == 200 and "moldy.oauth.completed" in finished.text
    sign_in.exchange.assert_awaited_once()
    assert (await client.get(path)).json()["status"] == "active"


async def test_two_popups_finish_independently(sign_in: SignIn, client: AsyncClient) -> None:
    first, second = await sign_in.start(client, "One"), await sign_in.start(client, "Two")
    for started in (second, first):
        assert "moldy.oauth.completed" in (await sign_in.finish(client, started)).text


@pytest.mark.parametrize("ending", ["connected", "declined", "refused"])
@pytest.mark.parametrize(
    ("page", "told"),
    [
        ("https://app.example", ["https://app.example"]),
        ("https://elsewhere.example", []),
        (None, []),
    ],
    ids=["allowed page", "other page", "unknown page"],
)
async def test_only_the_page_that_started_the_sign_in_hears_how_it_ended(
    sign_in: SignIn,
    client: AsyncClient,
    other: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    page: str | None,
    told: list[str],
    ending: str,
) -> None:
    """``refused``: a browser that did not start the sign-in opened its callback."""
    monkeypatch.setattr(settings, "cors_allowed_origins", "https://app.example,https://b.example")
    if page:
        client.headers["Origin"] = page
    started = await sign_in.start(client, "Inbox")
    query = {"error": "access_denied"} if ending == "declined" else {}

    closed = await sign_in.finish(other if ending == "refused" else client, started, **query)

    assert closed.status_code == (400 if ending == "refused" else 200)
    assert re.findall(r"https://\w+\.example", closed.text) == told


@pytest.mark.parametrize(
    ("session", "expected"), [("lax", "lax"), ("strict", "lax"), ("none", "none")]
)
async def test_the_cookie_only_reaches_the_callback_while_the_state_lives(
    sign_in: SignIn,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    session: str,
    expected: str,
) -> None:
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "cookie_samesite", session)
    client.base_url = "https://test"
    started = await sign_in.start(client, "Inbox")
    [cookie] = client.cookies.jar
    assert (cookie.path, cookie.secure, cookie.domain_specified) == (sign_in.callback, True, False)
    assert cookie.has_nonstandard_attr("HttpOnly")
    assert cookie.get_nonstandard_attr("SameSite") == expected
    assert cookie.expires is not None and 0 < cookie.expires - time.time() <= 30 * 60
    assert started["state"] not in f"{cookie.name}={cookie.value}"


@pytest.mark.parametrize("ending", ["connected", "declined", "rejected"])
async def test_the_cookie_goes_away_when_the_sign_in_ends(
    sign_in: SignIn, client: AsyncClient, ending: str
) -> None:
    started = await sign_in.start(client, "Inbox")
    assert len(client.cookies) == 1
    if ending == "rejected":
        sign_in.exchange.side_effect = InvalidGoogleGrant()
    query = {"error": "access_denied"} if ending == "declined" else {}
    await sign_in.finish(client, started, **query)
    assert len(client.cookies) == 0


@pytest.mark.parametrize(
    "path",
    [
        local.CALLBACK,
        remote.CALLBACK,
        "/prefix" + local.CALLBACK + "/",
        "/auth/callback/5f1c",
        "/api/auth/callback/5f1c/",
    ],
)
def test_the_access_log_has_no_code_or_state(path: str) -> None:
    args = ("127.0.0.1:5000", "GET", path + "?state=private&code=private", "1.1", 200)
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None
    )
    assert conversation_access_filter.filter(record)
    assert record.getMessage() == f'127.0.0.1:5000 - "GET {path} HTTP/1.1" 200'
