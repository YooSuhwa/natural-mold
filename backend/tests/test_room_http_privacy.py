"""Room discovery and membership HTTP diagnostics contain only declared field names."""

import logging
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import StatementError

from app.exception_handlers import register_exception_handlers
from app.security.conversation_access_log import conversation_access_filter
from tests.authz.unit_scope_fixture import TEST_ORG_ID


@pytest.mark.parametrize(
    ("target", "logged"),
    [
        ("/api/rooms?search=private-text", "/api/rooms"),
        ("/api/rooms/private-room?include_room_id=private-id", "/api/rooms"),
        ("/api/rooms/private-room/agent-candidates?search=private-text", "/api/rooms"),
        ("/api/resources/room/private-room/grants", "/api/resources/room"),
        ("/api/resources/room/private-room/transfer", "/api/resources/room"),
        ("/api/grants/private-id", "/api/grants/{grant_id}"),
        ("/api/orgs/private-org/principals?q=private-text", "/api/orgs/{org_id}/principals"),
    ],
)
def test_room_access_log_masks_client_ids_and_search(target: str, logged: str) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("private-client", "GET", target, "1.1", 200),
        None,
    )
    assert conversation_access_filter.filter(record)
    assert record.getMessage() == f'- - "GET {logged} HTTP/1.1" 200'


@pytest.mark.parametrize("path", ["/api/rooms-extra", "/api/resources/agent/test-id/grants"])
def test_unrelated_access_log_is_preserved(path: str) -> None:
    args = ("client", "GET", path + "?q=test", "1.1", 200)
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "", args, None)
    assert conversation_access_filter.filter(record)
    assert record.args == args


async def test_room_update_extra_and_invalid_enum_only_report_declared_fields(
    client: AsyncClient,
) -> None:
    response = await client.patch(
        "/api/rooms/private-path",
        json={"response_mode": "private-mode", "private-extra": {"private-key": "private-value"}},
    )
    assert response.status_code == 422
    details = response.json()["error"]["details"]
    assert sorted(item["loc"] for item in details) == [
        ["body"],
        ["body", "response_mode"],
        ["path", "room_id"],
    ]
    assert all(item["type"] == "invalid" for item in details)
    assert "private" not in response.text


async def test_room_list_bad_pagination_omits_search_and_query_values(client: AsyncClient) -> None:
    response = await client.get(
        "/api/rooms", params={"limit": "private-limit", "search": "private"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"] == [{"loc": ["query", "limit"], "type": "invalid"}]
    assert "private" not in response.text


async def test_room_share_unknown_principal_key_stops_at_principal(client: AsyncClient) -> None:
    response = await client.post(
        f"/api/resources/room/{TEST_ORG_ID}/grants",
        json={
            "principal": {"type": "user", "id": str(TEST_ORG_ID), "private-key": "private-value"},
            "level": "manager",
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"] == [
        {"loc": ["body", "principal"], "type": "invalid"}
    ]
    assert "private" not in response.text


async def test_shared_principal_search_omits_unknown_query_name(client: AsyncClient) -> None:
    response = await client.get(
        f"/api/orgs/{TEST_ORG_ID}/principals", params={"q": "private-query", "private-key": "x"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"] == [{"loc": ["query"], "type": "invalid"}]
    assert "private" not in response.text


async def test_room_sharing_denial_audit_uses_template_and_server_correlation_id(
    raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = AsyncMock()
    monkeypatch.setattr("app.services.audit_service.record_platform_event_best_effort", audit)
    response = await raw_client.get(
        "/api/resources/room/private-room/access?search=private-search",
        headers={"X-Request-ID": "private-header"},
    )
    assert response.status_code == 401
    audit.assert_awaited_once()
    assert audit.await_args is not None
    event = audit.await_args.kwargs
    assert event["target_id"] == "/api/resources/room/{resource_id}/access"
    assert UUID(event["request_id_override"]).version == 4
    assert "private" not in str(event)


async def test_room_database_error_is_handled_without_logging_search_parameters(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/api/rooms/{room_id}")
    async def room_search(room_id: UUID, search: str) -> None:
        raise StatementError("search failed", "SELECT :value", {"value": search}, OSError())

    @app.get("/other")
    async def unrelated_search() -> None:
        raise StatementError("unrelated failure", "SELECT 1", {}, OSError())

    # With the default raise_app_exceptions=True any uncaught database exception
    # would reach the caller (and be logged again by a live Uvicorn server).
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/rooms/{TEST_ORG_ID}", params={"search": "private-text"})
        assert response.status_code == 500
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"
        diagnostic = [
            record for record in caplog.records if record.name == "app.exception_handlers"
        ]
        assert len(diagnostic) == 1
        assert (
            diagnostic[0].getMessage() == "Database error on /api/rooms/{room_id} (StatementError)"
        )
        assert diagnostic[0].exc_info is None
        with pytest.raises(StatementError, match="unrelated failure"):
            await client.get("/other")
