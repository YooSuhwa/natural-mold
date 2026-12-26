"""The number a person sees with an error finds the failure in the server log."""

import logging
from collections.abc import AsyncIterator
from uuid import UUID

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.config import settings
from tests.shared_app import SharedApp

RAW = "kaboom at internal.example.test"


async def _broken() -> None:
    raise RuntimeError(RAW)


async def _unavailable() -> None:
    raise HTTPException(503, "잠시 후 다시 시도해 주세요.")


@pytest.fixture
async def web() -> AsyncIterator[AsyncClient]:
    app = SharedApp()
    app.add_api_route("/api/test-broken", _broken)
    app.add_api_route("/api/test-unavailable", _unavailable)
    app.add_api_route("/api/rooms/test-broken/{name}", _broken)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Origin": settings.cors_origins_list[0]},
    ) as client:
        yield client


@pytest.mark.parametrize(
    ("path", "status"), [("/api/test-broken", 500), ("/api/test-unavailable", 503)]
)
async def test_a_server_failure_carries_its_number_and_the_log_has_it(
    web: AsyncClient, caplog: pytest.LogCaptureFixture, path: str, status: int
) -> None:
    with caplog.at_level(logging.WARNING, logger="app"):
        response = await web.get(path)

    assert response.status_code == status
    number = response.headers["X-Request-Id"]
    assert UUID(number).version == 4
    assert RAW not in response.text
    assert any(number in record.getMessage() for record in caplog.records)


async def test_the_exception_is_logged_with_the_number(
    web: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = await web.get("/api/test-broken", headers={"X-Request-Id": "req-483"})

    assert response.headers["X-Request-Id"] == "req-483"
    [logged] = [record for record in caplog.records if record.exc_info]
    assert "req-483" in logged.getMessage()
    assert RAW in logged.getMessage()


async def test_a_web_app_on_another_address_can_read_the_number(web: AsyncClient) -> None:
    response = await web.get("/api/test-broken")

    assert response.headers["Access-Control-Allow-Origin"] == settings.cors_origins_list[0]
    assert "X-Request-Id" in response.headers["Access-Control-Expose-Headers"]


async def test_text_a_caller_sends_as_a_number_to_a_room_is_not_logged(
    web: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    await web.get("/api/rooms/test-broken/name", headers={"X-Request-Id": "private-text"})

    assert any(record.exc_info for record in caplog.records)
    assert "private-text" not in caplog.text
