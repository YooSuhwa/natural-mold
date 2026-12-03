"""Tests for the greenfield Tools domain (M3).

Covers:
- Catalog endpoint surfaces every registered :class:`ToolDefinition`.
- CRUD round-trips, parameter validation, per-user isolation.
- ``http_request`` runner via :class:`httpx.MockTransport`.
- Naver search runner uses a credential's GenericAuth recipe.
"""

from __future__ import annotations

import json
import uuid
from typing import cast
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.platform_scope import PlatformScope
from app.credentials.creation import CredentialCreation
from app.models.model import Model
from app.models.tool import Tool
from app.models.user import User
from app.services import research_search_policy
from app.tools import registry as tool_registry_mod
from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.execution_scope import ToolRunOptions, ToolRunTarget
from app.tools.parameters import FieldDef, FieldKind
from app.tools.registry import ToolRegistry
from app.tools.registry import registry as tool_registry
from app.tools.runner import run_tool
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID, override_get_current_user
from tests.sqlite_test_engine import TestSession


@pytest.fixture(autouse=True)
async def _ensure_test_user(db: AsyncSession):
    existing = await db.execute(select(User).where(User.id == TEST_USER_ID))
    if existing.scalar_one_or_none() is None:
        db.add(User(id=TEST_USER_ID, email="test@test.com", name="Test User"))
        await db.commit()
    await ensure_unit_scope(db, await override_get_current_user())
    await db.commit()


# -- Catalog -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_types_catalog(client: AsyncClient) -> None:
    response = await client.get("/api/tool-types")
    assert response.status_code == 200
    keys = {item["key"] for item in response.json()}
    assert {
        "http_request",
        "tavily_search",
        "research_search",
        "naver_search_blog",
        "naver_search_news",
        "naver_search_image",
        "naver_search_shop",
        "naver_search_local",
        "google_search_web",
        "google_search_image",
        "google_search_news",
        "gmail_send",
        "google_calendar_event",
        "google_chat_message",
    } <= keys


async def test_register_and_select_the_builtin_clock_for_a_fixed_agent(
    client: AsyncClient, db: AsyncSession
) -> None:
    key = "builtin:current_datetime"
    definition = await client.get(f"/api/tool-types/{key}")
    assert definition.status_code == 200
    assert definition.json()["parameters"] == []
    assert definition.json()["requires_credential"] is False

    created = await client.post("/api/tools", json={"definition_key": key, "name": "현재 시각"})
    assert created.status_code == 201
    tool = created.json()
    assert tool["registration_state"] == "approved" and tool["credential_mode"] == "none"
    assert tool["user_id"] == str(TEST_USER_ID)
    listing = await client.get("/api/tools", params={"definition_key": key, "enabled": True})
    assert [item["id"] for item in listing.json()] == [tool["id"]]

    model = Model(provider="openai", model_name="fixture", display_name="Fixture")
    db.add(model)
    await db.commit()
    hitl = {
        "type": "human_in_the_loop",
        "params": {
            "interrupt_on": {
                "current_datetime": {"allowed_decisions": ["approve", "reject"]},
            }
        },
    }
    agent = await client.post(
        "/api/agents",
        json={
            "name": "시각 확인",
            "system_prompt": "시간을 확인합니다.",
            "identity_mode": "fixed",
            "model_id": str(model.id),
            "tool_ids": [tool["id"]],
            "middleware_configs": [hitl],
        },
    )
    assert agent.status_code == 201
    assert [item["id"] for item in agent.json()["tools"]] == [tool["id"]]
    assert hitl in agent.json()["middleware_configs"]

    run_url = f"/api/tools/{tool['id']}/run"
    ran = await client.post(run_url)
    assert ran.status_code == 200 and ran.json()["success"]
    assert ran.json()["result"]["timezone"] == "Asia/Seoul"
    extra = await client.post(run_url, json={"runtime_args": {"timezone": "UTC"}})
    assert extra.status_code == 200 and not extra.json()["success"]


@pytest.mark.asyncio
async def test_tool_display_names_fit_korean_ui(client: AsyncClient) -> None:
    response = await client.get("/api/tool-types")
    assert response.status_code == 200
    names = {item["key"]: item["display_name"] for item in response.json()}
    assert all("—" not in name for name in names.values())
    expected = {
        "http_request": "HTTP 요청",
        "gmail_send": "Gmail 보내기",
        "google_calendar_event": "Google 캘린더",
        "google_search_web": "Google 웹 검색",
        "google_search_image": "Google 이미지 검색",
        "google_search_news": "Google 뉴스 검색",
        "naver_search_blog": "네이버 블로그 검색",
        "naver_search_news": "네이버 뉴스 검색",
        "naver_search_image": "네이버 이미지 검색",
        "naver_search_shop": "네이버 쇼핑 검색",
        "naver_search_local": "네이버 지역 검색",
    }
    for key, display_name in expected.items():
        assert names[key] == display_name
    assert names["google_chat_message"] == "Google Chat"


@pytest.mark.asyncio
async def test_tool_type_detail_carries_parameters(client: AsyncClient) -> None:
    response = await client.get("/api/tool-types/http_request")
    assert response.status_code == 200
    body = response.json()
    names = [p["name"] for p in body["parameters"]]
    assert "method" in names and "url" in names
    assert "http_bearer" in body["credential_definition_keys"]


@pytest.mark.asyncio
async def test_tool_type_unknown(client: AsyncClient) -> None:
    response = await client.get("/api/tool-types/no-such-tool")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_runtime_only_flag_survives_catalog_serialization(
    client: AsyncClient,
) -> None:
    """The tool-create form needs ``runtime_only`` to know which inputs to hide.

    Pydantic strips unknown keys, so the response schema must declare the field
    or the frontend silently renders every parameter as user-editable.
    """

    response = await client.get("/api/tool-types/naver_search_news")
    assert response.status_code == 200
    body = response.json()
    query_field = next(p for p in body["parameters"] if p["name"] == "query")
    assert query_field["runtime_only"] is True


# -- CRUD --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_tool_round_trip(client: AsyncClient, db: AsyncSession) -> None:
    response = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Ping",
            "parameters": {
                "method": "GET",
                "url": "https://example.com",
            },
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    tool_id = uuid.UUID(body["id"])
    assert body["definition_key"] == "http_request"
    assert body["enabled"] is True

    row = (await db.execute(select(Tool).where(Tool.id == tool_id))).scalar_one()
    assert row.parameters is not None
    assert row.parameters["url"] == "https://example.com"
    assert row.user_id == TEST_USER_ID


@pytest.mark.asyncio
async def test_create_tool_unknown_definition(client: AsyncClient) -> None:
    response = await client.post(
        "/api/tools",
        json={
            "definition_key": "no_such_tool",
            "name": "x",
            "parameters": {},
        },
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_create_tool_missing_required_parameter(client: AsyncClient) -> None:
    # Required params are intentionally not enforced server-side: agents may fill
    # them in at runtime. The endpoint should accept the partial payload.
    response = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Bad",
            "parameters": {"method": "GET"},  # missing 'url' — allowed by design
        },
    )
    assert response.status_code == 201


@pytest.mark.asyncio
async def test_create_tool_skips_runtime_only_required_check(
    client: AsyncClient,
) -> None:
    """``query`` is ``runtime_only`` — the operator never fills it at create time."""

    response = await client.post(
        "/api/tools",
        json={
            "definition_key": "naver_search_news",
            "name": "naver news",
            "parameters": {},  # no query — the agent supplies it at call time
        },
    )
    assert response.status_code == 201, response.text


@pytest.mark.asyncio
async def test_create_tool_rejects_cross_user_credential(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    other_user_id = uuid.uuid4()
    db.add(User(id=other_user_id, email="other-tools@test.com", name="Other"))
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="http_bearer", name="other bearer", data={"token": "secret"}
        ),
        unit_context(other_user_id),
    )
    await db.commit()

    response = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Bad Credential",
            "parameters": {"method": "GET", "url": "https://example.com"},
            "credential_id": str(cred.id),
        },
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_patch_tool_rejects_system_credential(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    system_cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="http_bearer", name="system bearer", data={"token": "secret"}
        ),
        PlatformScope(),
    )
    await db.commit()
    create = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Needs Credential",
            "parameters": {"method": "GET", "url": "https://example.com"},
        },
    )
    tool_id = create.json()["id"]

    response = await client.patch(
        f"/api/tools/{tool_id}",
        json={"credential_id": str(system_cred.id)},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_list_tools_filters(client: AsyncClient) -> None:
    await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "A",
            "parameters": {"method": "GET", "url": "https://a"},
            "enabled": True,
        },
    )
    await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "B",
            "parameters": {"method": "GET", "url": "https://b"},
            "enabled": False,
        },
    )
    listing = await client.get("/api/tools?enabled=true")
    assert listing.status_code == 200
    items = listing.json()
    assert len(items) == 1
    assert items[0]["name"] == "A"


@pytest.mark.asyncio
async def test_patch_tool(client: AsyncClient) -> None:
    create = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Old",
            "parameters": {"method": "GET", "url": "https://x"},
        },
    )
    tool_id = create.json()["id"]
    patch = await client.patch(
        f"/api/tools/{tool_id}",
        json={"name": "Renamed", "enabled": False},
    )
    assert patch.status_code == 200
    body = patch.json()
    assert body["name"] == "Renamed"
    assert body["enabled"] is False


@pytest.mark.asyncio
async def test_delete_tool(client: AsyncClient, db: AsyncSession) -> None:
    create = await client.post(
        "/api/tools",
        json={
            "definition_key": "http_request",
            "name": "Bye",
            "parameters": {"method": "GET", "url": "https://x"},
        },
    )
    tool_id = uuid.UUID(create.json()["id"])
    response = await client.delete(f"/api/tools/{tool_id}")
    assert response.status_code == 204
    row = (await db.execute(select(Tool).where(Tool.id == tool_id))).scalar_one_or_none()
    assert row is None


@pytest.mark.asyncio
async def test_other_user_cannot_access(client: AsyncClient, db: AsyncSession) -> None:
    other_id = uuid.uuid4()
    db.add(User(id=other_id, email="other@test.com", name="Other"))
    await db.commit()
    db.add(
        Tool(
            user_id=other_id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            definition_key="http_request",
            name="Other's Tool",
            parameters={"method": "GET", "url": "https://x"},
        )
    )
    await db.commit()
    listing = await client.get("/api/tools")
    names = [t["name"] for t in listing.json()]
    assert "Other's Tool" not in names


# -- Run endpoint --------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_endpoint_stamps_last_used_at(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    """POST /api/tools/{id}/run 성공 시 last_used_at 스탬프 계약 잠금.

    스탬프는 tool_service.run_tool_instance에 있는데(Stage 2에서 라우터로부터
    이동) 엔드포인트 경유 테스트가 없어 제거 mutation이 미검출이었다
    (적대 리뷰 실증). 실패 run은 스탬프가 찍히지 않아야 한다.
    """

    from app.tools.runner import ToolRunResult

    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="Stamp Me",
        parameters={"method": "GET", "url": "https://api.example.com/ping"},
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)
    assert tool.last_used_at is None

    async def _fail(
        db: AsyncSession, target: ToolRunTarget, options: ToolRunOptions
    ) -> ToolRunResult:
        assert target.context.user_id == TEST_USER_ID
        assert options.registry is tool_registry
        return ToolRunResult(success=False, error="boom")

    monkeypatch.setattr("app.services.tool_service.run_tool", _fail)
    failed = await client.post(f"/api/tools/{tool.id}/run")
    assert failed.status_code == 200
    assert failed.json()["success"] is False
    await db.refresh(tool)
    assert tool.last_used_at is None

    async def _ok(
        db: AsyncSession, target: ToolRunTarget, options: ToolRunOptions
    ) -> ToolRunResult:
        assert target.context.user_id == TEST_USER_ID
        assert options.registry is tool_registry
        return ToolRunResult(success=True, result={"ok": True}, http_status=200)

    monkeypatch.setattr("app.services.tool_service.run_tool", _ok)
    succeeded = await client.post(f"/api/tools/{tool.id}/run")
    assert succeeded.status_code == 200
    assert succeeded.json()["success"] is True
    await db.refresh(tool)
    assert tool.last_used_at is not None


# -- Runner: HTTP Request ----------------------------------------------------


@pytest.mark.asyncio
async def test_run_http_request_with_mock_transport(
    db: AsyncSession,
) -> None:
    """The http_request runner issues a real HTTP call through MockTransport."""

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps({"ok": True}).encode(),
        )

    transport = httpx.MockTransport(handler)
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="Test",
        parameters={
            "method": "POST",
            "url": "https://api.example.com/v1/echo",
            "json_body": {"hello": "world"},
        },
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)

    async with httpx.AsyncClient(transport=transport) as client:
        result = await run_tool(
            db,
            ToolRunTarget(tool.id, unit_context(TEST_USER_ID)),
            ToolRunOptions(registry=tool_registry, http_client=client),
        )

    assert result.success, result.error
    assert result.http_status == 200
    assert result.result["body"] == {"ok": True}
    assert captured["method"] == "POST"
    assert captured["url"] == "https://api.example.com/v1/echo"


@pytest.mark.asyncio
async def test_run_http_request_with_credential(db: AsyncSession) -> None:
    """When a Bearer credential is bound, the runner injects the Authorization header."""

    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="http_bearer", name="bearer", data={"token": "supersecret"}
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"ok": True})

    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="With Auth",
        parameters={
            "method": "GET",
            "url": "https://api.example.com/v1/secret",
            "_credential_definition_key": "http_bearer",
        },
        credential_id=cred.id,
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await run_tool(
            db,
            ToolRunTarget(tool.id, unit_context(TEST_USER_ID)),
            ToolRunOptions(registry=tool_registry, http_client=client),
        )

    assert result.success, result.error
    assert captured["auth"] == "Bearer supersecret"


# -- Runner: Naver via GenericAuth -------------------------------------------


@pytest.mark.asyncio
async def test_run_naver_search_uses_credential_headers(db: AsyncSession) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="naver_search",
            name="naver",
            data={"client_id": "id-1", "client_secret": "sec-2"},
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["client_id"] = request.headers.get("X-Naver-Client-Id")
        captured["client_secret"] = request.headers.get("X-Naver-Client-Secret")
        return httpx.Response(
            200,
            json={"total": 0, "items": []},
        )

    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="naver_search_blog",
        name="Blog",
        parameters={"query": "fastapi"},
        credential_id=cred.id,
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await run_tool(
            db,
            ToolRunTarget(tool.id, unit_context(TEST_USER_ID)),
            ToolRunOptions(registry=tool_registry, http_client=client),
        )

    assert result.success, result.error
    assert "openapi.naver.com/v1/search/blog.json" in captured["url"]
    assert captured["client_id"] == "id-1"
    assert captured["client_secret"] == "sec-2"


# -- Runner: Tavily hosted search -------------------------------------------


@pytest.mark.asyncio
async def test_run_tavily_search_uses_hosted_env_key(monkeypatch) -> None:
    monkeypatch.setattr("app.config.settings.tavily_api_key", "tvly-test")

    monkeypatch.setattr(research_search_policy, "tenant_session", lambda _: TestSession())
    definition = tool_registry.get("tavily_search")
    assert definition is not None
    assert definition.credential_definition_keys == []
    assert definition.runner is not None

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "query": "langgraph deep agents",
                "answer": "Deep Agents build on LangGraph.",
                "results": [
                    {
                        "title": "Deep Agents",
                        "url": "https://example.com/deep-agents",
                        "content": "Deep Agents are built for long-running work.",
                        "raw_content": "x" * 6100,
                        "score": 0.97,
                        "published_date": "2026-05-31",
                    }
                ],
                "response_time": 0.2,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await definition.runner(
            ToolRunContext(
                parameters={
                    "query": "langgraph deep agents",
                    "max_results": 99,
                    "search_depth": "advanced",
                    "topic": "news",
                    "time_range": "week",
                    "include_answer": "true",
                    "include_raw_content": True,
                },
                search_actor=research_search_policy.ResearchSearchActor(
                    TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID
                ),
                credentials=None,
                http_client=client,
            )
        )

    body = cast(dict[str, object], captured["body"])
    assert captured["url"] == "https://api.tavily.com/search"
    assert captured["auth"] == "Bearer tvly-test"
    assert body["max_results"] == 10
    assert body["search_depth"] == "advanced"
    assert result["answer"] == "Deep Agents build on LangGraph."
    assert result["results"][0]["raw_content"].endswith("...[truncated]")


@pytest.mark.asyncio
async def test_run_tavily_search_requires_hosted_key(monkeypatch) -> None:
    monkeypatch.setattr("app.config.settings.tavily_api_key", "")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    definition = tool_registry.get("tavily_search")
    assert definition is not None
    assert definition.runner is not None

    transport = httpx.MockTransport(lambda _request: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(
            ValueError,
            match="TAVILY_API_KEY is not configured on the backend server",
        ):
            await definition.runner(
                ToolRunContext(
                    parameters={"query": "langgraph deep agents"},
                    credentials=None,
                    http_client=client,
                )
            )


# -- Runner: validation / error envelope -------------------------------------


@pytest.mark.asyncio
async def test_run_tool_returns_error_envelope_on_missing_credential(
    db: AsyncSession,
) -> None:
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="naver_search_blog",
        name="No Cred",
        parameters={"query": "x"},
        credential_id=None,
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)

    result = await run_tool(
        db,
        ToolRunTarget(tool.id, unit_context(TEST_USER_ID)),
        ToolRunOptions(registry=tool_registry),
    )
    assert result.success is False
    assert result.error is not None
    assert "credential" in result.error.lower()


@pytest.mark.asyncio
async def test_run_tool_uses_verified_outbound_client_when_it_owns_client(
    db: AsyncSession,
) -> None:
    async def _runner(ctx: ToolRunContext) -> dict[str, bool]:
        assert ctx.http_client is not None
        return {"ok": True}

    local = ToolRegistry()
    local.register(
        ToolDefinition(
            key="local_ssl_probe",
            display_name="Local SSL Probe",
            description="",
            parameters=[],
            runner=_runner,
        )
    )
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="local_ssl_probe",
        name="SSL Probe",
        parameters={},
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)

    # F-11: the shared trust store and the SSRF guard come from outbound_http_client().
    with patch("app.tools.runner.outbound_http_client") as client_cls:
        client_cls.return_value.aclose = AsyncMock()
        result = await run_tool(
            db, ToolRunTarget(tool.id, unit_context(TEST_USER_ID)), ToolRunOptions(registry=local)
        )

    assert result.success, result.error
    assert client_cls.call_args.kwargs.get("ssrf_guard") is True


@pytest.mark.asyncio
async def test_registry_is_singleton() -> None:
    """``app.tools.registry`` must expose the populated singleton."""

    assert tool_registry_mod is not None
    assert tool_registry.get("http_request") is not None


def test_register_local_definition_round_trip() -> None:
    """A test-only registry round trip — no global pollution."""

    from app.tools.registry import ToolRegistry

    async def _runner(_ctx: ToolRunContext) -> str:
        return "hi"

    local = ToolRegistry()
    definition = ToolDefinition(
        key="local_only",
        display_name="Local",
        description="",
        parameters=[FieldDef(name="x", display_name="X", kind=FieldKind.STRING)],
        runner=_runner,
    )
    local.register(definition)
    assert local.get("local_only") is definition
    assert "local_only" in [d.key for d in local.all()]
