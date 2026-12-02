"""Public run validation reports the input field without reflecting submitted values."""

import logging
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from httpx import AsyncClient

from app.config import settings
from app.security.conversation_access_log import conversation_access_filter
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.parametrize(
    "invalid_message",
    [
        {"id": "msg", "role": "confidential-discriminator", "content": "confidential-text"},
        {
            "id": "msg",
            "role": "user",
            "content": [{"type": "confidential-discriminator", "text": "confidential-text"}],
        },
        {
            "id": "msg",
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "confidential-discriminator", "confidential-key": "value"},
                }
            ],
        },
    ],
)
async def test_invalid_ag_ui_union_only_identifies_public_message_field(
    client: AsyncClient, invalid_message: dict[str, object]
) -> None:
    conversation_id = await seed_conversation_with_agent()
    response = await client.post(
        f"/api/conversations/{conversation_id}/ag-ui/runs",
        json={"threadId": str(conversation_id), "runId": "public", "messages": [invalid_message]},
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"] == [{"loc": ["body", "messages"], "type": "invalid"}]
    assert "confidential" not in response.text


async def test_invalid_ag_ui_json_and_missing_fields_keep_safe_diagnostics(
    client: AsyncClient,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    url = f"/api/conversations/{conversation_id}/ag-ui/runs"
    malformed = await client.post(
        url, content=b'{"messages": confidential}', headers={"Content-Type": "application/json"}
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["details"] == [{"loc": ["body"], "type": "invalid"}]
    assert "confidential" not in malformed.text

    missing = await client.post(url, json={"threadId": str(conversation_id), "messages": []})
    assert missing.status_code == 422
    assert missing.json()["error"]["details"] == [{"loc": ["body", "runId"], "type": "missing"}]


async def test_unrelated_route_keeps_per_field_validation_message(client: AsyncClient) -> None:
    conversation_id = await seed_conversation_with_agent()
    response = await client.patch(
        f"/api/conversations/{conversation_id}", json={"title": ["value"]}
    )
    assert response.status_code == 422
    detail = response.json()["error"]["details"][0]
    assert detail["loc"] == ["body", "title"]
    assert detail["type"] == "string_type" and detail["msg"]


@pytest.mark.parametrize("kind", ["ag-ui", "company-settings", "company-preview"])
async def test_transport_limit_precedes_json_parsing_even_without_content_length(
    kind: str, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    if kind == "ag-ui":
        monkeypatch.setattr(settings, "conversation_gate_ag_ui_max_bytes", 32)
        method = "POST"
        url = f"/api/conversations/{await seed_conversation_with_agent()}/ag-ui/runs"
        limit = 32
    else:
        method = "PUT"
        url = f"/api/tenants/{TEST_TENANT_ID}/guardrails/conversation-gate"
        if kind == "company-preview":
            method = "POST"
            url += "/preview"
        limit = 16 * 1024

    async def chunks() -> AsyncIterator[bytes]:
        yield b"{" + b" " * (limit - 1)
        yield b"oversized-private-data"

    response = await client.request(
        method, url, content=chunks(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "HTTP_413"
    assert "private" not in response.text


@pytest.mark.parametrize(
    "path",
    [
        "/api/conversations/private-id/ag-ui/runs/private-run/stream?cursor=private",
        "/api/tenants/private-id/guardrails/conversation-gate?private=query",
        "/api/tenants/private-id/guardrails/conversation-gate/preview?private=query",
    ],
)
def test_conversation_access_log_uses_route_template(path: str) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("private-client", "GET", path, "1.1", 200),
        None,
    )
    assert conversation_access_filter.filter(record)
    assert "private" not in record.getMessage()
    assert "/api/" in record.getMessage()


async def test_denied_read_audit_does_not_copy_client_run_or_correlation_id(
    raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = AsyncMock()
    monkeypatch.setattr("app.services.audit_service.record_platform_event_best_effort", audit)
    url = f"/api/conversations/{TEST_TENANT_ID}/ag-ui/runs/client-marker/stream"
    response = await raw_client.get(url, headers={"X-Request-ID": "client-marker"})
    assert response.status_code == 401
    audit.assert_awaited_once()
    assert audit.await_args is not None
    event = audit.await_args.kwargs
    assert event["target_id"].endswith("/runs/{public_run_id:path}/stream")
    assert UUID(event["request_id_override"]).version == 4
    assert "client-marker" not in str(event)
