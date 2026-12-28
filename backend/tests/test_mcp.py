"""Tests for the MCP server / tool API (M3).

The MCP Python SDK does live network IO — patch
:func:`app.mcp.client.connect_and_list` so each test pins a synthetic probe
result. This keeps the suite hermetic while still exercising the router,
discovery upsert, env_vars interpolation, and status transitions.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient, HTTPStatusError, Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.credentials.registry import registry
from app.exceptions import AppError
from app.marketplace.install.bindings import _materialize_mcp_tool_snapshot
from app.mcp import client as mcp_client
from app.mcp import discovery as mcp_discovery
from app.mcp import review
from app.mcp.client import build_env_vars, build_headers
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.user import User
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, override_get_current_user


@pytest.fixture(autouse=True)
async def _ensure_test_user(db: AsyncSession):
    existing = await db.execute(select(User).where(User.id == TEST_USER_ID))
    if existing.scalar_one_or_none() is None:
        db.add(User(id=TEST_USER_ID, email="test@test.com", name="Test User"))
        await db.commit()
    await ensure_unit_scope(db, await override_get_current_user())
    await db.commit()


def _patch_probe(monkeypatch, payload: dict[str, Any]) -> None:
    """Force both ``client`` and ``discovery`` modules to use the stub."""

    async def _stub(**_: Any) -> dict[str, Any]:
        return payload

    monkeypatch.setattr(mcp_client, "connect_and_list", _stub)
    monkeypatch.setattr(mcp_discovery, "connect_and_list", _stub)


@pytest.mark.asyncio
async def test_create_mcp_server(client: AsyncClient, db: AsyncSession) -> None:
    response = await client.post(
        "/api/mcp-servers",
        json={
            "name": "Demo",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
            "headers": {"X-Trace": "1"},
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    server_id = uuid.UUID(body["id"])
    assert body["status"] == "unknown"
    assert body["transport"] == "streamable_http"

    row = (await db.execute(select(McpServer).where(McpServer.id == server_id))).scalar_one()
    assert row.url == "https://mcp.example.com"
    assert row.headers == {"X-Trace": "1"}


@pytest.mark.asyncio
async def test_create_mcp_server_invalid_transport_combo(
    client: AsyncClient,
) -> None:
    response = await client.post(
        "/api/mcp-servers",
        json={"name": "no url", "transport": "streamable_http"},
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_mcp_server_rejects_cross_user_credential(
    client: AsyncClient, db: AsyncSession
) -> None:
    other_user_id = uuid.uuid4()
    db.add(User(id=other_user_id, email="other-mcp@test.com", name="Other"))
    blob, key_id, field_keys = credential_service.encrypt_data({"token": "secret"})
    credential = Credential(
        user_id=other_user_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_bearer",
        name="other-token",
        data_encrypted=blob,
        key_id=key_id,
        field_keys=field_keys,
    )
    db.add(credential)
    await db.commit()

    response = await client.post(
        "/api/mcp-servers",
        json={
            "name": "bad credential",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
            "credential_id": str(credential.id),
        },
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_patch_mcp_server_rejects_system_credential(
    client: AsyncClient, db: AsyncSession
) -> None:
    create = await client.post(
        "/api/mcp-servers",
        json={
            "name": "owned",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
        },
    )
    assert create.status_code == 201
    blob, key_id, field_keys = credential_service.encrypt_data({"token": "system"})
    credential = Credential(
        user_id=None,
        definition_key="http_bearer",
        name="system-token",
        data_encrypted=blob,
        key_id=key_id,
        field_keys=field_keys,
        is_system=True,
        org_id=None,
        tenant_id=None,
    )
    db.add(credential)
    await db.commit()

    response = await client.patch(
        f"/api/mcp-servers/{create.json()['id']}",
        json={"credential_id": str(credential.id)},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_get_mcp_server_with_tools(client: AsyncClient, db: AsyncSession) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="A",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.flush()
    db.add(
        McpTool(
            server_id=server.id,
            name="echo",
            description="echoes",
            input_schema={"type": "object"},
        )
    )
    await db.commit()
    response = await client.get(f"/api/mcp-servers/{server.id}")
    assert response.status_code == 200
    body = response.json()
    assert len(body["tools"]) == 1
    assert body["tools"][0]["name"] == "echo"


@pytest.mark.asyncio
async def test_patch_mcp_server(client: AsyncClient, db: AsyncSession) -> None:
    create = await client.post(
        "/api/mcp-servers",
        json={
            "name": "old",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
        },
    )
    sid = create.json()["id"]
    patch = await client.patch(
        f"/api/mcp-servers/{sid}",
        json={"name": "new", "headers": {"X-A": "1"}},
    )
    assert patch.status_code == 200
    body = patch.json()
    assert body["name"] == "new"
    assert body["headers"] == {"X-A": "1"}


@pytest.mark.asyncio
async def test_patch_mcp_server_rejects_inconsistent_payload(
    client: AsyncClient, db: AsyncSession
) -> None:
    """update 경로의 transport/url/command 정합성 검증 계약 잠금.

    create 경로만 잠겨 있으면 mcp_service.update_server의
    validate_payload_consistency를 제거해도 전 테스트가 그린이었다
    (Stage 2 적대 리뷰 mutation 실증) — 비정합 config가 조용히 저장되면
    런타임 MCP 연결 실패로 이어진다.
    """

    create = await client.post(
        "/api/mcp-servers",
        json={
            "name": "consistent",
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
        },
    )
    assert create.status_code == 201
    sid = create.json()["id"]

    drop_url = await client.patch(f"/api/mcp-servers/{sid}", json={"url": None})
    assert drop_url.status_code == 422

    to_stdio = await client.patch(f"/api/mcp-servers/{sid}", json={"transport": "stdio"})
    assert to_stdio.status_code == 422

    row = (await db.execute(select(McpServer).where(McpServer.id == uuid.UUID(sid)))).scalar_one()
    assert row.transport == "streamable_http"
    assert row.url == "https://mcp.example.com"


@pytest.mark.asyncio
async def test_delete_mcp_server_cascades_tools(client: AsyncClient, db: AsyncSession) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="X",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.flush()
    db.add(McpTool(server_id=server.id, name="t1"))
    await db.commit()
    sid = server.id

    response = await client.delete(f"/api/mcp-servers/{sid}")
    assert response.status_code == 204

    remaining_tools = (
        (await db.execute(select(McpTool).where(McpTool.server_id == sid))).scalars().all()
    )
    assert remaining_tools == []
    remaining_servers = (
        await db.execute(select(McpServer).where(McpServer.id == sid))
    ).scalar_one_or_none()
    assert remaining_servers is None


@pytest.mark.asyncio
async def test_test_endpoint_marks_connected(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Hello",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.commit()

    _patch_probe(
        monkeypatch,
        {
            "success": True,
            "server_info": {"name": "demo", "version": "1.0"},
            "tools": [
                {"name": "echo", "description": "", "input_schema": {}},
                {"name": "add", "description": "", "input_schema": {}},
            ],
            "error": None,
        },
    )

    response = await client.post(f"/api/mcp-servers/{server.id}/test")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["status"] == "connected"
    assert body["tool_count"] == 2

    await db.refresh(server)
    assert server.status == "connected"
    assert server.last_tool_count == 2
    assert server.last_pinged_at is not None


@pytest.mark.asyncio
async def test_test_endpoint_marks_auth_needed_on_401(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Auth",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.commit()

    _patch_probe(
        monkeypatch,
        {
            "success": False,
            "server_info": {},
            "tools": [],
            "error": "HTTP 401 Unauthorized",
        },
    )

    response = await client.post(f"/api/mcp-servers/{server.id}/test")
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "auth_needed"


async def test_a_server_that_does_not_answer_in_time_is_marked_as_timed_out(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Silent",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.commit()
    server_id = server.id

    async def silent(*_args: Any, **_kwargs: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(mcp_client.sdk, "discover", silent)

    body = (await client.post(f"/api/mcp-servers/{server_id}/test")).json()
    assert (body["success"], body["status"]) == (False, "timeout")
    assert "did not answer within" in body["error"]
    assert (await client.get(f"/api/mcp-servers/{server_id}")).json()["status"] == "timeout"


async def _offering(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[mcp_client.sdk.ToolDefinition]]:
    """A registered server's address in the API, and the tools it answers with."""
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Catalog",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.commit()
    listed: list[mcp_client.sdk.ToolDefinition] = []

    async def answer(*_args: Any, **_kwargs: Any) -> Any:
        return mcp_client.sdk.ServerInfo(), list(listed)

    monkeypatch.setattr(mcp_client.sdk, "discover", answer)
    return f"/api/mcp-servers/{server.id}", listed


def _tools(
    count: int, length: int = 0, form: int = 0, prefix: str = "tool"
) -> list[mcp_client.sdk.ToolDefinition]:
    inputs = {"type": "object", "properties": {"x" * form: {}}} if form else {}
    return [
        mcp_client.sdk.ToolDefinition(f"{prefix}_{n}", "x" * length, inputs) for n in range(count)
    ]


async def test_a_server_that_lists_too_much_is_refused_and_keeps_its_tools(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, listed = await _offering(db, monkeypatch)
    listed[:] = _tools(3_200, 400, 2_000)
    assert (await client.post(f"{url}/discover")).json()["success"] is True

    preview = {"transport": "streamable_http", "url": "https://mcp.example.com"}
    for case, offered in {
        "descriptions": _tools(3_200, 1_000),
        "tools": _tools(5_001),
        "input forms": _tools(11, 0, 1_000_000),
    }.items():
        listed[:] = offered
        for action in ("test", "discover"):
            body = (await client.post(f"{url}/{action}")).json()
            assert (body["success"], body["auth_status"]) == (False, "tools_too_large"), case
            assert body["status"] == "connected", case
        body = (await client.post("/api/mcp-servers/probe", json=preview)).json()
        assert (body["success"], body["status"], body["tools"]) == (False, "tools_too_large", [])

    page = (await client.get(url)).json()
    assert page["status"] == "connected"
    kept = page["tools"]
    assert (len(kept), {len(tool["description"]) for tool in kept}) == (3_200, {400})


@pytest.mark.parametrize(("limit", "most"), [("MOST_TOOLS", 5), ("MOST_TEXT", 500)])
async def test_a_server_cannot_pile_up_tools_by_renaming_them(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    most: int,
) -> None:
    monkeypatch.setattr(f"app.mcp.limits.{limit}", most)
    url, listed = await _offering(db, monkeypatch)
    listed[:] = _tools(3, 100, prefix="old")
    assert (await client.post(f"{url}/discover")).json()["success"] is True

    listed[:] = _tools(3, 100, prefix="new")
    body = (await client.post(f"{url}/discover")).json()
    assert (body["success"], body["auth_status"]) == (False, "tools_too_large")
    assert (body["status"], body["tools"]) == ("connected", [])

    listed[:] = _tools(3, 90, prefix="old")
    assert (await client.post(f"{url}/discover")).json()["success"] is True
    names = {tool["name"] for tool in (await client.get(url)).json()["tools"]}
    assert names == {"old_0", "old_1", "old_2"}


@pytest.mark.parametrize("state", ["pending", "approved"])
@pytest.mark.parametrize(
    ("limit", "most", "long"), [("MOST_TEXT", 700, (200, 0)), ("MOST_SCHEMA", 900, (0, 200))]
)
async def test_a_server_cannot_pile_up_definitions_a_few_tools_at_a_time(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    most: int,
    long: tuple[int, int],
    state: str,
) -> None:
    monkeypatch.setattr(f"app.mcp.limits.{limit}", most)
    url, listed = await _offering(db, monkeypatch)
    listed[:] = _tools(5)
    assert (await client.post(f"{url}/discover")).json()["success"] is True
    await db.execute(update(McpTool).values(review_state=state))
    await db.commit()

    for number, tool in enumerate(_tools(5, *long)):
        listed[:] = [tool]
        body = (await client.post(f"{url}/test")).json()
        assert body["status"] == "connected"
        fits = number < 3
        assert (body["success"], body["auth_status"]) == (fits, None if fits else "tools_too_large")

    rows = list(await db.scalars(select(McpTool).execution_options(populate_existing=True)))
    sizes = [len(f"{row.description}{row.input_schema}{row.pending_definition}") for row in rows]
    assert sum(size > 200 for size in sizes) == 3


@pytest.mark.parametrize(
    ("limit", "most", "less", "long"),
    [("MOST_TEXT", 700, 500, (200, 0)), ("MOST_SCHEMA", 900, 700, (0, 200))],
)
async def test_approving_changes_keeps_the_limit_and_a_server_over_it_can_shrink(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    most: int,
    less: int,
    long: tuple[int, int],
) -> None:
    monkeypatch.setattr(f"app.mcp.limits.{limit}", most)
    url, listed = await _offering(db, monkeypatch)
    listed[:] = _tools(4)
    assert (await client.post(f"{url}/discover")).json()["success"] is True
    short, grown = _tools(4), _tools(4, *long)

    async def changes_to(*tools: mcp_client.sdk.ToolDefinition) -> bool:
        listed[:] = tools
        accepted = (await client.post(f"{url}/test")).json()["success"]
        for row in await db.scalars(select(McpTool).execution_options(populate_existing=True)):
            if row.review_state != "approved" or row.pending_definition is not None:
                review.decide(
                    row,
                    "approve",
                    reviewer_id=TEST_USER_ID,
                    server_url="https://mcp.example.com",
                    expected_fingerprint=None,
                )
        await db.commit()
        return accepted

    assert await changes_to(*short)
    assert await changes_to(*grown[:3])
    assert not await changes_to(grown[3])

    monkeypatch.setattr(f"app.mcp.limits.{limit}", less)
    assert not await changes_to(grown[3])
    assert await changes_to(short[0])
    assert not await changes_to(grown[3])
    assert await changes_to(short[1])
    assert await changes_to(grown[3])


async def test_updating_from_a_package_between_checks_keeps_the_limit(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.mcp.limits.MOST_TEXT", 1_000)
    url, listed = await _offering(db, monkeypatch)
    server_id = (await db.scalars(select(McpServer.id))).one()

    async def update_with(long: int) -> None:
        package = [
            {"name": tool.name, "description": "a" * (900 if number == long else 1)}
            for number, tool in enumerate(_tools(4))
        ]
        server = await db.get_one(McpServer, server_id)
        await _materialize_mcp_tool_snapshot(db, server=server, payload={"tool_snapshot": package})
        await db.commit()

    await update_with(0)
    listed[:] = [_tools(4, 900)[0]]
    assert (await client.post(f"{url}/test")).json()["success"] is True

    with pytest.raises(AppError) as refused:
        await update_with(1)
    assert refused.value.code == "MARKETPLACE_INVALID_PACKAGE"
    await db.rollback()

    await update_with(0)
    rows = list(await db.scalars(select(McpTool).execution_options(populate_existing=True)))
    assert [row.name for row in rows if row.pending_definition is not None] == ["tool_0"]
    assert sorted(len(row.description or "") for row in rows) == [1, 1, 1, 900]


@pytest.mark.asyncio
async def test_discover_persists_tools(client: AsyncClient, db: AsyncSession, monkeypatch) -> None:
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Disc",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.commit()
    sid = server.id

    _patch_probe(
        monkeypatch,
        {
            "success": True,
            "server_info": {},
            "tools": [
                {
                    "name": "alpha",
                    "description": "alpha tool",
                    "input_schema": {"type": "object"},
                    "metadata": {
                        "ui": {
                            "resourceUri": "ui://alpha/dashboard",
                            "visibility": ["model", "app"],
                        }
                    },
                },
                {
                    "name": "beta",
                    "description": "beta tool",
                    "input_schema": {"type": "object"},
                },
            ],
            "error": None,
        },
    )

    response = await client.post(f"/api/mcp-servers/{sid}/discover")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert sorted(t["name"] for t in body["tools"]) == ["alpha", "beta"]

    rows = (await db.execute(select(McpTool).where(McpTool.server_id == sid))).scalars().all()
    assert {r.name for r in rows} == {"alpha", "beta"}
    alpha = next(row for row in rows if row.name == "alpha")
    assert alpha.metadata_json == {
        "ui": {
            "resourceUri": "ui://alpha/dashboard",
            "visibility": ["model", "app"],
        }
    }


@pytest.mark.asyncio
async def test_discover_preserves_stale_tools_and_marks_last_seen(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    """Stale tools are kept (M26) so agent_mcp_tools links don't dangle.

    Fresh tools get ``last_seen_at`` populated; stale rows keep their
    pre-existing (or NULL) timestamp so the UI can flag them.
    """

    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Stale",
        transport="streamable_http",
        url="https://mcp.example.com",
    )
    db.add(server)
    await db.flush()
    db.add(McpTool(server_id=server.id, name="old"))
    await db.commit()
    sid = server.id

    _patch_probe(
        monkeypatch,
        {
            "success": True,
            "server_info": {},
            "tools": [{"name": "fresh", "description": "", "input_schema": {}}],
            "error": None,
        },
    )

    await client.post(f"/api/mcp-servers/{sid}/discover")

    rows = (await db.execute(select(McpTool).where(McpTool.server_id == sid))).scalars().all()
    by_name = {r.name: r for r in rows}
    assert set(by_name) == {"fresh", "old"}
    assert by_name["fresh"].last_seen_at is not None
    assert by_name["old"].last_seen_at is None


def test_build_headers_resolves_credential_template() -> None:
    out = build_headers(
        {"Authorization": "=Bearer {{ $credentials.token }}"},
        {"token": "xyz"},
    )
    assert out == {"Authorization": "Bearer xyz"}


def test_build_env_vars_resolves_credential_template() -> None:
    out = build_env_vars(
        {
            "OPENAI_API_KEY": "={{ $credentials.api_key }}",
            "STATIC": "constant",
        },
        {"api_key": "sk-secret"},
    )
    assert out == {"OPENAI_API_KEY": "sk-secret", "STATIC": "constant"}


def test_build_headers_skips_when_empty() -> None:
    assert build_headers(None, None) == {}
    assert build_headers({}, None) == {}


@pytest.mark.asyncio
async def test_connect_and_list_stdio_invokes_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """``transport='stdio'`` launches the command and lists its tools over stdio."""
    import sys
    from pathlib import Path

    monkeypatch.setattr(mcp_client.settings, "mcp_connection_timeout", 60)
    script = Path(__file__).parent / "fixtures" / "mcp_stdio_ping_server.py"
    result = await mcp_client.connect_and_list(
        transport="stdio",
        url=None,
        command=sys.executable,
        args=[str(script)],
        env_vars={"FOO": "bar"},
    )

    assert result["success"] is True, result["error"]
    assert result["server_info"] == {"name": "stub", "version": "0.0.1"}
    [tool] = result["tools"]
    assert (tool["name"], tool["description"]) == ("ping", "ping bar")
    assert tool["metadata"] == {
        "ui": {"resourceUri": "ui://ping/dashboard", "visibility": ["model", "app"]}
    }


@pytest.mark.asyncio
async def test_connect_and_list_stdio_requires_command() -> None:
    result = await mcp_client.connect_and_list(transport="stdio", url=None, command=None)
    assert result["success"] is False
    assert "command" in (result["error"] or "").lower()


@pytest.mark.asyncio
async def test_import_mcp_servers_creates_and_skips(client: AsyncClient, db: AsyncSession) -> None:
    existing = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="dup",
        transport="streamable_http",
        url="https://old.example.com",
    )
    db.add(existing)
    await db.commit()

    payload = {
        "mcpServers": {
            "filesystem": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem"],
                "env": {"FOO": "bar"},
            },
            "supabase": {
                "transport": "streamable_http",
                "url": "https://supabase.example.com/mcp",
                "headers": {"Authorization": "Bearer X"},
            },
            "dup": {
                "transport": "streamable_http",
                "url": "https://new.example.com",
            },
            "broken": {
                "args": ["x"],
            },
        },
        "overwrite": False,
    }
    response = await client.post("/api/mcp-servers/import", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 1
    assert body["updated"] == 0
    assert body["skipped"] == 1
    assert any(e["name"] == "broken" for e in body["errors"])

    rows = (
        (await db.execute(select(McpServer).where(McpServer.user_id == TEST_USER_ID)))
        .scalars()
        .all()
    )
    by_name = {r.name: r for r in rows}
    assert "filesystem" not in by_name
    assert any(e["name"] == "filesystem" and "stdio" in e["reason"] for e in body["errors"])
    assert by_name["supabase"].url == "https://supabase.example.com/mcp"
    assert by_name["dup"].url == "https://old.example.com"


@pytest.mark.asyncio
async def test_import_mcp_servers_overwrite_updates_in_place(
    client: AsyncClient, db: AsyncSession
) -> None:
    existing = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="dup",
        transport="streamable_http",
        url="https://old.example.com",
    )
    db.add(existing)
    await db.commit()
    original_id = existing.id

    payload = {
        "mcpServers": {
            "dup": {
                "transport": "streamable_http",
                "url": "https://new.example.com",
                "description": "updated",
            }
        },
        "overwrite": True,
    }
    response = await client.post("/api/mcp-servers/import", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["updated"] == 1
    assert body["created"] == 0

    await db.refresh(existing)
    assert existing.id == original_id
    assert existing.url == "https://new.example.com"
    assert existing.description == "updated"


@pytest.mark.asyncio
async def test_export_mcp_servers_omits_secrets(client: AsyncClient, db: AsyncSession) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="http_bearer", name="export-bearer", data={"token": "SECRET"}
        ),
        unit_context(TEST_USER_ID),
    )
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="exp",
        transport="streamable_http",
        url="https://exp.example.com",
        headers={"Authorization": "=Bearer {{ $credentials.token }}"},
        credential_id=cred.id,
    )
    db.add(server)
    await db.commit()

    response = await client.get("/api/mcp-servers/export")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "exp" in payload["mcpServers"]
    entry = payload["mcpServers"]["exp"]
    assert entry["transport"] == "streamable_http"
    assert entry["url"] == "https://exp.example.com"
    assert entry["headers"]["Authorization"] == "=Bearer {{ $credentials.token }}"
    assert entry["credential_id"] == str(cred.id)
    assert "SECRET" not in response.text


@pytest.mark.asyncio
async def test_export_mcp_servers_sorted_by_name(client: AsyncClient, db: AsyncSession) -> None:
    """export의 이름순 정렬 계약(list_servers order_by_name=True) 잠금 —
    단일 서버 픽스처로는 정렬 분기가 실행만 되고 단언되지 않았다.

    이름 오름차순(alpha 먼저)을 생성 시간 오름차순과 일부러 어긋나게
    만들어야 한다 — alpha를 먼저 만들면 기본 정렬(created_at desc)이
    [zeta, alpha]가 되어 이름순 [alpha, zeta]와 구별된다. 반대로 zeta를
    먼저 만들면 두 정렬이 우연히 일치해 mutation이 그린으로 통과한다
    (fresh-eyes 리뷰에서 실증된 거짓 자물쇠)."""

    db.add(
        McpServer(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            name="alpha",
            transport="streamable_http",
            url="https://a.example.com",
        )
    )
    await db.flush()
    db.add(
        McpServer(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            name="zeta",
            transport="streamable_http",
            url="https://z.example.com",
        )
    )
    await db.commit()

    response = await client.get("/api/mcp-servers/export")
    assert response.status_code == 200
    assert list(response.json()["mcpServers"].keys()) == ["alpha", "zeta"]


@pytest.mark.asyncio
async def test_register_mcp_health_job_skips_when_scheduler_idle() -> None:
    """The job is idempotent and a no-op when the scheduler isn't running."""

    from app.scheduler import MCP_HEALTH_JOB_ID, get_scheduler, register_mcp_health_job

    scheduler = get_scheduler()
    assert not scheduler.running
    register_mcp_health_job()
    assert scheduler.get_job(MCP_HEALTH_JOB_ID) is None


@pytest.mark.asyncio
async def test_poll_mcp_servers_health_updates_columns(db: AsyncSession, monkeypatch) -> None:
    """One sweep populates ``health_status`` / ``health_polled_at`` for every
    enabled server, regardless of probe success."""

    from app.scheduler import poll_mcp_servers_health

    ok_server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="ok",
        transport="streamable_http",
        url="https://ok.example.com",
    )
    bad_server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="bad",
        transport="streamable_http",
        url="https://bad.example.com",
    )
    db.add_all([ok_server, bad_server])
    await db.commit()
    ok_id = ok_server.id
    bad_id = bad_server.id

    async def _stub_test_server(_db, server):
        if server.name == "ok":
            return {"success": True, "tools": [], "server_info": {}, "error": None}
        return {
            "success": False,
            "tools": [],
            "server_info": {},
            "error": "boom",
        }

    from app.mcp import discovery as mcp_discovery

    monkeypatch.setattr(mcp_discovery, "test_server", _stub_test_server)

    from app import scheduler as scheduler_module
    from tests.conftest import TestSession

    monkeypatch.setattr(scheduler_module, "async_session", TestSession)

    counters = await poll_mcp_servers_health()
    assert counters["checked"] == 2
    assert counters["ok"] == 1
    assert counters["error"] == 1

    async with TestSession() as fresh:
        ok_row = await fresh.get(McpServer, ok_id)
        bad_row = await fresh.get(McpServer, bad_id)
        assert ok_row is not None and ok_row.health_status == "ok"
        assert ok_row.health_polled_at is not None
        assert bad_row is not None and bad_row.health_status == "error"
        assert bad_row.health_message == "boom"


def test_build_skills_prompt_renders_block() -> None:
    from app.skills.prompt import build_skills_prompt

    out = build_skills_prompt(
        [
            {"name": "Slides", "slug": "slides", "description": "make decks"},
            {"name": "PDF", "slug": "pdf"},
        ]
    )
    assert "## Available Skills" in out
    assert "**Slides**: make decks" in out
    assert "/skills/slides/SKILL.md" in out
    assert "**PDF**: (no description)" in out


def test_build_skills_prompt_empty_returns_blank() -> None:
    from app.skills.prompt import build_skills_prompt

    assert build_skills_prompt([]) == ""
    assert build_skills_prompt([None, None]) == ""


@pytest.mark.asyncio
async def test_discovery_uses_credential_payload_for_headers(db: AsyncSession, monkeypatch) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="http_bearer", name="mcp-bearer", data={"token": "T-123"}
        ),
        unit_context(TEST_USER_ID),
    )
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Auth-MCP",
        transport="streamable_http",
        url="https://mcp.example.com",
        headers={"Authorization": "=Bearer {{ $credentials.token }}"},
        credential_id=cred.id,
    )
    db.add(server)
    await db.commit()

    captured: dict[str, Any] = {}

    async def _stub(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {
            "success": True,
            "server_info": {},
            "tools": [],
            "error": None,
        }

    monkeypatch.setattr(mcp_client, "connect_and_list", _stub)
    monkeypatch.setattr(mcp_discovery, "connect_and_list", _stub)

    await mcp_discovery.test_server(db, server)
    assert captured["headers"] == {"Authorization": "Bearer T-123"}
    assert captured["credentials"] == {"token": "T-123"}


@pytest.mark.asyncio
async def test_test_endpoint_marks_auth_needed_when_oauth_refresh_fails(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="expired",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": 1,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Expired OAuth MCP",
        transport="streamable_http",
        url="https://mcp.example.com",
        credential_id=cred.id,
    )
    db.add(server)
    await db.commit()

    async def fail_refresh(_credentials: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("refresh token revoked")

    definition = registry.require("mcp_oauth2")
    monkeypatch.setattr(definition, "pre_authentication", fail_refresh)

    response = await client.post(f"/api/mcp-servers/{server.id}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "auth_needed"
    assert "refresh token revoked" in body["error"]


@pytest.mark.asyncio
async def test_probe_endpoint_returns_soft_failure_when_oauth_refresh_fails(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="expired",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": 1,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    async def fail_refresh(_credentials: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("refresh token revoked")

    definition = registry.require("mcp_oauth2")
    monkeypatch.setattr(definition, "pre_authentication", fail_refresh)

    response = await client.post(
        "/api/mcp-servers/probe",
        json={
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
            "credential_id": str(cred.id),
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert body["tools"] == []
    assert "refresh token revoked" in body["error"]


def _provider_answer(code: int) -> HTTPStatusError:
    request = Request("POST", "https://issuer.example/token")
    return HTTPStatusError(
        f"{code} from provider", request=request, response=Response(code, request=request)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (RuntimeError("refresh token revoked"), "auth_needed"),
        (_provider_answer(503), "transient"),
    ],
)
async def test_probe_endpoint_says_whether_a_failed_refresh_is_temporary(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch,
    failure: Exception,
    status: str,
) -> None:
    """The wizard tells provider trouble (try again later) from a refused refresh."""
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="expired",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": 1,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    async def fail_refresh(_credentials: dict[str, Any]) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", fail_refresh)

    response = await client.post(
        "/api/mcp-servers/probe",
        json={
            "transport": "streamable_http",
            "url": "https://mcp.example.com",
            "credential_id": str(cred.id),
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["success"], body["status"]) == (False, status)


@pytest.mark.asyncio
async def test_probe_endpoint_says_that_a_server_did_not_answer_in_time(
    client: AsyncClient, monkeypatch
) -> None:
    async def silent(**_: Any) -> dict[str, Any]:
        return {"success": False, "error": "no answer within 10 s", "status": "timeout"}

    monkeypatch.setattr("app.routers.mcp.connect_and_list", silent)

    response = await client.post(
        "/api/mcp-servers/probe",
        json={"transport": "streamable_http", "url": "https://mcp.example.com"},
    )

    assert response.json()["status"] == "timeout", response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["test", "discover"])
@pytest.mark.parametrize(
    ("failure", "auth_status"),
    [
        (RuntimeError("refresh token revoked"), "auth_needed"),
        (_provider_answer(503), "transient"),
    ],
)
async def test_a_saved_servers_test_and_discover_say_whether_a_failed_refresh_is_temporary(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch,
    action: str,
    failure: Exception,
    auth_status: str,
) -> None:
    """The detail dialog tells provider trouble (try again later) from a refused refresh."""
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="expired",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": 1,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    server = McpServer(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        name="Expired OAuth MCP",
        transport="streamable_http",
        url="https://mcp.example.com",
        credential_id=cred.id,
    )
    db.add(server)
    await db.commit()

    async def fail_refresh(_credentials: dict[str, Any]) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", fail_refresh)

    response = await client.post(f"/api/mcp-servers/{server.id}/{action}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["success"], body["auth_status"]) == (False, auth_status)
