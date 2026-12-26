from base64 import b64encode
from collections.abc import AsyncIterator
from functools import partial

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import tool_factory
from app.authz.runtime import legacy_service
from app.models.organization import Tenant
from app.models.tool import AgentToolLink, Tool
from app.outbound.client import outbound_http_client
from app.services.chat.runtime_context import build_tools_config
from tests.authz.e01_support import add_agent
from tests.authz.f05_support import identity, loaded, secret
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, override_get_current_user
from tests.connections.versions import connection_headers
from tests.tool_gateway.dispatch_policy import allow_registered_call

URL = "https://inventory.example.test/items/blue"
VALUE = "synthetic-inventory-profile"


async def _connect(
    client: httpx.AsyncClient, db: AsyncSession, definition: str, data: dict[str, str]
) -> tuple[Tool, Tenant]:
    scope = await ensure_unit_scope(db, await override_get_current_user())
    company = await db.get_one(Tenant, scope.tenant_id)
    assert "connection_providers" not in (company.settings or {})
    tool = Tool(
        user_id=scope.user_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        definition_key="http_request",
        name="재고 확인",
        credential_mode="per_user",
        credential_definition_key=definition,
        parameters={"method": "GET", "url": URL},
    )
    db.add(tool)
    await db.commit()
    start = await client.post(
        "/api/connections/start",
        headers=await connection_headers(client),
        json={"definition_key": definition, "label": "내 재고 계정"},
    )
    assert start.status_code == 200, start.text
    assert start.json()["kind"] == "form"
    profile_id = start.json()["connection_id"]
    completed = await client.post(
        f"/api/connections/{profile_id}/complete",
        headers=await connection_headers(client),
        json={"data": data},
    )
    assert completed.status_code == 200, completed.text
    assert completed.json() == {"kind": "active", "connection_id": profile_id}
    bound = await client.put(
        f"/api/credential-bindings/tool/{tool.id}",
        headers=await connection_headers(client),
        json={"profile_id": profile_id, "is_default": True},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["profile_id"] == profile_id and bound.json()["is_default"]
    assert VALUE not in completed.text and VALUE not in bound.text
    return tool, company


@pytest.fixture
async def requests(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[httpx.Request]]:
    delivered: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        delivered.append(request)
        return httpx.Response(200, json={"available": 7})

    factory = partial(outbound_http_client, transport=httpx.MockTransport(receive))
    monkeypatch.setattr("app.tools.runner.outbound_http_client", factory)
    async with factory() as chat_client:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: chat_client)
        yield delivered


@pytest.mark.parametrize(
    ("definition", "data", "header", "expected"),
    [
        ("http_bearer", {"token": VALUE}, "Authorization", f"Bearer {VALUE}"),
        (
            "http_api_key",
            {"api_key": VALUE, "header_name": "X-Stock-Account"},
            "X-Stock-Account",
            VALUE,
        ),
        (
            "http_basic",
            {"username": "stock", "password": VALUE},
            "Authorization",
            "Basic " + b64encode(f"stock:{VALUE}".encode()).decode(),
        ),
    ],
    ids=["bearer", "custom-header", "basic"],
)
async def test_first_builtin_connection_authenticates_a_tool_without_provider_settings(
    client: httpx.AsyncClient,
    db: AsyncSession,
    requests: list[httpx.Request],
    definition: str,
    data: dict[str, str],
    header: str,
    expected: str,
) -> None:
    tool, company = await _connect(client, db, definition, data)
    assert not requests
    result = await client.post(f"/api/tools/{tool.id}/run")
    assert result.status_code == 200, result.text
    assert result.json()["success"], result.text
    [request] = requests
    assert (request.method, str(request.url)) == ("GET", URL)
    assert request.headers.get_list(header) == [expected]
    assert result.json()["result"]["body"] == {"available": 7}
    assert VALUE not in result.text and expected not in result.text
    await db.refresh(company)
    assert "connection_providers" not in (company.settings or {})


async def test_chat_uses_the_same_builtin_connection_after_approval(
    client: httpx.AsyncClient, db: AsyncSession, requests: list[httpx.Request]
) -> None:
    tool, _ = await _connect(client, db, "http_bearer", {"token": VALUE})
    agent = await add_agent(db, owner=TEST_USER_ID)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await allow_registered_call(db, tool)
    [config] = await build_tools_config(
        await loaded(db, agent),
        context=unit_context(TEST_USER_ID),
        db=db,
        identity=identity(agent),
        authz=legacy_service(),
    )
    selected = tool_factory.create_tool_for_runtime(config)
    assert selected is not None
    answer = await selected.ainvoke({})
    assert "available" in str(answer) and VALUE not in str(answer)
    [request] = requests
    assert (request.method, str(request.url)) == ("GET", URL)
    assert request.headers.get_list("Authorization") == [f"Bearer {VALUE}"]


async def test_conflicting_custom_authentication_header_stops_before_delivery(
    client: httpx.AsyncClient, db: AsyncSession, requests: list[httpx.Request]
) -> None:
    tool, _ = await _connect(
        client, db, "http_api_key", {"api_key": VALUE, "header_name": "X-Stock-Account"}
    )
    result = await client.post(
        f"/api/tools/{tool.id}/run",
        json={"runtime_args": {"headers": {"x-stock-account": "duplicate"}}},
    )
    assert result.status_code == 200, result.text
    assert not result.json()["success"] and result.json()["error"]
    assert VALUE not in result.text
    assert not requests


async def test_saved_shared_api_key_without_a_header_uses_the_default(
    client: httpx.AsyncClient, db: AsyncSession, requests: list[httpx.Request]
) -> None:
    scope = await ensure_unit_scope(db, await override_get_current_user())
    account = await secret(db, TEST_USER_ID, VALUE, definition_key="http_api_key")
    tool = Tool(
        user_id=scope.user_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        definition_key="http_request",
        name="기존 재고 계정",
        credential_id=account.id,
        parameters={"method": "GET", "url": URL},
    )
    db.add(tool)
    await db.commit()
    result = await client.post(f"/api/tools/{tool.id}/run")
    assert result.status_code == 200 and result.json()["success"], result.text
    [request] = requests
    assert request.headers.get_list("X-API-Key") == [VALUE]
    assert "authorization" not in request.headers
