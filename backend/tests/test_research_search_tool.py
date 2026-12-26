"""Real tool dispatch with SQLite organization policy and isolated provider transports."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import JsonValue
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import tool_factory
from app.models.organization import Organization
from app.models.research_search_usage import ResearchSearchUsage
from app.services import research_search_policy as policy
from app.tools.definitions.search_transport import ResearchSearchError, SearchUnavailable
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from tests.fixtures.search_dispatch import registered_search, transport_scope
from tests.sqlite_test_engine import TestSession

if TYPE_CHECKING:
    from tests.authz.org_context_fixture import OrgFixture

pytest_plugins = ["tests.authz.org_context_fixture"]
ENDPOINT = "https://internal-search.example/dept/search"


@pytest.fixture
def actor(monkeypatch: pytest.MonkeyPatch, org_fixture: OrgFixture) -> policy.ResearchSearchActor:
    monkeypatch.setattr(policy, "tenant_session", lambda _: TestSession())

    monkeypatch.setattr(
        "app.services.search_credentials.dispatch", transport_scope("only-for-search-test")
    )
    return policy.ResearchSearchActor(org_fixture.tenant, org_fixture.first, org_fixture.user.id)


async def permit(
    db: AsyncSession, actor: policy.ResearchSearchActor, providers: list[str], budget: int = 5
) -> None:
    org = await db.get(Organization, actor.org_id)
    assert org is not None
    search_policy: dict[str, JsonValue] = {
        "providers": [*providers],
        "monthly_attempt_limit": budget,
        "searxng_endpoint": ENDPOINT if "searxng" in providers else None,
    }
    org.settings = {"research_search": search_policy}
    await db.commit()


async def test_chat_falls_back_once_preserving_period_and_source(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    actor: policy.ResearchSearchActor,
) -> None:
    await permit(db, actor, ["tavily", "searxng"])
    recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    requests: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        if req.url.host == "api.tavily.com":
            assert req.headers["authorization"] == "Bearer only-for-search-test"
            assert json.loads(req.content) == {
                "query": "sensitive project",
                "include_usage": True,
                "time_range": "day",
                "max_results": 2,
                "include_published_date": True,
                "filter_by_published_date": True,
            }
            return httpx.Response(503, text="provider detail must remain private")
        assert str(req.url) == ENDPOINT
        assert "authorization" not in req.headers
        assert parse_qs(req.content.decode()) == {
            "q": ["sensitive project"],
            "format": ["json"],
            "time_range": ["day"],
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Old", "url": "https://old.example", "publishedDate": "2020-01-01"},
                    {"title": "Undated", "url": "https://no-date.example"},
                    {"title": "No source", "url": "javascript:alert(1)", "publishedDate": recent},
                    {
                        "title": "Original",
                        "url": "https://source.example/article",
                        "content": "Passage",
                        "publishedDate": recent,
                    },
                    {
                        "title": "Duplicate",
                        "url": "https://source.example/article",
                        "publishedDate": recent,
                    },
                ]
            },
        )

    caplog.set_level(logging.INFO)
    with monkeypatch.context() as m:
        for hook in ("run_pre", "run_post", "run_failure"):
            m.setattr(tool_factory.hooks, hook, AsyncMock())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            m.setattr(tool_factory, "get_tool_http_client", lambda: client)
            tool = tool_factory.create_tool_for_runtime(
                {
                    "definition_key": "research_search",
                    "name": "research_search",
                    "tool_id": await registered_search(db, actor, "research_search"),
                    "tenant_id": str(actor.tenant_id),
                    "org_id": str(actor.org_id),
                    "user_id": str(actor.user_id),
                }
            )
            assert tool is not None
            result = await tool.ainvoke(
                {"query": "  sensitive\n project  ", "time_range": "day", "max_results": 2}
            )
    assert len(requests) == 2
    assert result == {
        "query": "sensitive project",
        "provider": "searxng",
        "time_range": "day",
        "results": [
            {
                "title": "Original",
                "url": "https://source.example/article",
                "content": "Passage",
                "published_date": recent,
                "provider": "searxng",
            }
        ],
    }
    assert await db.scalar(select(func.sum(ResearchSearchUsage.attempts))) == 2
    assert "provider=searxng" in caplog.text
    assert "sensitive project" not in caplog.text and "only-for-search-test" not in caplog.text


@pytest.mark.parametrize(
    ("providers", "period", "limit", "status", "hosts", "error"),
    [
        ([], "", 5, 503, [], "not enabled"),
        (["searxng"], "week", 5, 503, [], "requested period"),
        (["tavily", "searxng"], "week", 5, 503, ["api.tavily.com"], "Retry later"),
        (["tavily", "searxng"], "day", 0, 200, [], "budget"),
        (["tavily", "searxng"], "day", 1, 503, ["api.tavily.com"], "budget"),
        (["tavily", "searxng"], "", 5, 403, ["api.tavily.com"], "denied access"),
        (["tavily", "searxng"], "", 5, 429, ["api.tavily.com"], "rate limit"),
        (["tavily", "searxng"], "", 5, 307, ["api.tavily.com"], "refused"),
        (
            ["tavily", "searxng"],
            "",
            5,
            503,
            ["api.tavily.com", "internal-search.example"],
            "Retry later",
        ),
    ],
)
async def test_policy_and_provider_errors_bound_external_calls(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
    providers: list[str],
    period: str,
    limit: int,
    status: int,
    hosts: list[str],
    error: str,
) -> None:
    await permit(db, actor, providers, limit)
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        return httpx.Response(
            status,
            headers={"Location": "https://unauthorized.example/search"},
            text="provider private query detail",
        )

    definition = registry.require("research_search")
    assert definition.runner is not None
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        with pytest.raises(ValueError, match=error) as raised:
            await definition.runner(
                ToolRunContext({"query": "test", "time_range": period}, None, client, actor)
            )
    assert calls == hosts
    assert "internal-search.example" not in str(raised.value)
    assert "private" not in str(raised.value)


async def test_transport_outage_and_revocation_are_rechecked_between_attempts(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
) -> None:
    await permit(db, actor, ["tavily", "searxng"])
    calls = []

    async def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.host)
        await permit(db, actor, ["tavily"])
        raise httpx.ConnectError("private provider details", request=req)

    definition = registry.require("research_search")
    assert definition.runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(policy.SearchPolicyError, match="not permitted"):
            await definition.runner(ToolRunContext({"query": "demo"}, None, client, actor))
    assert calls == ["api.tavily.com"]


@pytest.mark.parametrize(
    ("status", "upstream", "expected"),
    [
        (200, {"results": [], "unresponsive_engines": [["engine", "timeout"]]}, SearchUnavailable),
        (
            200,
            {"results": [], "unresponsive_engines": [["engine", "CAPTCHA"]]},
            ResearchSearchError,
        ),
        (200, {"results": None}, ResearchSearchError),
    ],
)
async def test_ambiguous_provider_failure_is_never_a_success(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
    status: int,
    upstream: dict[str, object],
    expected: type[Exception],
) -> None:
    await permit(db, actor, ["searxng"])
    definition = registry.require("research_search")
    assert definition.runner
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=upstream))
    ) as client:
        with pytest.raises(expected) as err:
            await definition.runner(ToolRunContext({"query": "query"}, None, client, actor))
        assert type(err.value) is expected


async def test_primary_success_preserves_source_and_does_not_fan_out(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
) -> None:
    await permit(db, actor, ["tavily", "searxng"])
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Source",
                        "url": "https://original.example/path",
                        "content": "snippet",
                        "published_date": "Fri, 06 Nov 2026 10:00:00 GMT",
                    }
                ]
            },
        )

    definition = registry.require("research_search")
    assert definition.runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await definition.runner(ToolRunContext({"query": "query"}, None, client, actor))
    assert seen == ["api.tavily.com"]
    assert result["results"] == [
        {
            "title": "Source",
            "url": "https://original.example/path",
            "content": "snippet",
            "published_date": "2026-11-06T10:00:00+00:00",
            "provider": "tavily",
        }
    ]


async def test_legacy_direct_api_obeys_explicit_policy_and_redacts_upstream_errors(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
) -> None:
    from app.authz.org_context import OrgContext
    from app.models.tool import Tool
    from app.tools.execution_scope import ToolRunOptions, ToolRunTarget
    from app.tools.runner import run_tool

    context = OrgContext(user_id=actor.user_id, tenant_id=actor.tenant_id, org_id=actor.org_id)
    tool = Tool(
        user_id=actor.user_id,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        name="Old",
        definition_key="tavily_search",
        parameters={"query": "original"},
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(401, text="internal response must stay private")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        options = ToolRunOptions(registry=registry, http_client=client)
        await permit(db, actor, ["searxng"])
        blocked = await run_tool(db, ToolRunTarget(tool.id, context), options)
        assert not blocked.success and not seen
        await permit(db, actor, ["tavily", "searxng"])
        failure = await run_tool(db, ToolRunTarget(tool.id, context), options)
    assert seen == ["api.tavily.com"]
    assert not failure.success and failure.http_status == 401
    assert failure.error and "denied access" in failure.error
    assert "internal response" not in failure.error


async def test_oversize_response_does_not_buffer_entire_body_or_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tools.definitions import search_transport

    monkeypatch.setattr(search_transport, "_MAX_RESPONSE_BYTES", 65536)
    chunks = []

    async def oversized():
        for i in range(10):
            chunks.append(i)
            yield b"x" * 65536

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=oversized())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ResearchSearchError, match="maximum size"):
            await search_transport.provider_post(client, ENDPOINT)
    assert chunks == [0, 1]


async def test_shared_transport_never_sends_or_accepts_provider_cookies_across_orgs(
    db: AsyncSession,
    actor: policy.ResearchSearchActor,
    org_fixture: OrgFixture,
) -> None:
    from app.outbound.client import outbound_http_client

    second_org = await db.get(Organization, org_fixture.second)
    assert second_org is not None
    other = policy.ResearchSearchActor(second_org.tenant_id, second_org.id, actor.user_id)
    for current in (actor, other):
        await permit(db, current, ["searxng"])

    cookies = []

    def handler(req: httpx.Request) -> httpx.Response:
        cookies.append(req.headers.get("cookie"))
        assert req.headers.get("accept-encoding") == "identity"
        return httpx.Response(
            200, headers={"Set-Cookie": "provider_session=private; Path=/"}, json={"results": []}
        )

    definition = registry.require("research_search")
    assert definition.runner
    async with outbound_http_client(
        transport=httpx.MockTransport(handler), ssrf_guard=True
    ) as client:
        client.cookies.set("unrelated", "sensitive", domain="internal-search.example", path="/")
        for current in (actor, other):
            await definition.runner(ToolRunContext({"query": "safe"}, None, client, current))
        assert cookies == [None, None]
        assert client.cookies.get("provider_session") is None
        assert client.cookies.get("unrelated") == "sensitive"


async def test_malformed_legacy_row_is_a_public_terminal_error(
    actor: policy.ResearchSearchActor,
    db: AsyncSession,
) -> None:
    await permit(db, actor, ["tavily"])
    definition = registry.require("tavily_search")
    assert definition.runner
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": [None]}))
    ) as client:
        with pytest.raises(ResearchSearchError, match="invalid result"):
            await definition.runner(ToolRunContext({"query": "safe"}, None, client, actor))


@pytest.mark.parametrize("provider", ["tavily", "searxng", "tavily_search"])
async def test_public_sources_exclude_temporary_download_credentials_before_truncation(
    db: AsyncSession, actor: policy.ResearchSearchActor, provider: str
) -> None:
    legacy = provider == "tavily_search"
    await permit(db, actor, ["tavily" if legacy else provider])
    signed = "https://media.example/x?X-Amz-Credential=temp%2Fdate&X-Amz-Signature=opaque"
    source = "https://science.example/calendar?year=2027#moon"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "answer": "read " + signed,
                "results": [
                    {"title": "File", "url": signed},
                    {"url": source, "title": "See " + signed.replace("X-Amz-", "X-Goog-")},
                    {"url": source, "content": "x" * 5990 + signed},
                    {"url": source, "raw_content": signed} if legacy else {},
                    {"url": source, "title": "신월", "content": "원문"},
                ],
            },
        )

    tool = registry.require("tavily_search" if legacy else "research_search")
    assert tool.runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await tool.runner(ToolRunContext({"query": "달력"}, None, client, actor))
    assert [(row["title"], row["url"]) for row in result["results"]] == [("신월", source)]
    assert "opaque" not in str(result)
    assert result.get("answer") is None


@pytest.mark.parametrize(
    ("name", "credentials"),
    [
        ("google_search_web", {"api_key": "test", "cse_id": "example"}),
        ("naver_search_news", {"client_id": "test", "client_secret": "example"}),
    ],
)
async def test_search_connectors_exclude_temporary_links_in_nested_metadata(
    name, credentials
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "link": "https://example.org/page",
                        "media": [{"url": "https://example.org/a?X-Goog-Signature=opaque"}],
                    },
                    {"link": "https://example.org/calendar?year=2027"},
                ]
            },
        )

    tool = registry.require(name)
    assert tool.runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        output = await tool.runner(ToolRunContext({"query": "moon"}, credentials, client))
    assert output["items"] == [{"link": "https://example.org/calendar?year=2027"}]


async def test_web_search_filters_both_rendered_text_and_artifact(monkeypatch) -> None:
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

    rows = [
        {"link": "https://example.org/page?signature=opaque"},
        {"link": "https://example.org/date?year=2027"},
    ]
    monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", lambda *args: rows)
    tool = tool_factory._build_web_search_tool()
    result = await tool.ainvoke(
        {"type": "tool_call", "name": "web_search", "args": {"query": "moon"}, "id": "src"}
    )
    assert result.artifact == rows[1:]
    assert "opaque" not in result.content and "?year=2027" in result.content


@pytest.mark.parametrize("definition_key", ["research_search", "tavily_search"])
@pytest.mark.parametrize(
    "options",
    [
        {"period_id": "from-another-request"},
        {"time_range": "month", "period_id": "foreign"},
        {"start_date": "2026-01-01", "end_date": "2026-02-01"},
    ],
)
async def test_unsupported_period_never_becomes_an_unbounded_paid_query(
    db, actor, monkeypatch, definition_key, options
):
    await permit(db, actor, ["tavily", "searxng"])
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: client)
        for hook in ("run_pre", "run_post", "run_failure"):
            monkeypatch.setattr(tool_factory.hooks, hook, AsyncMock())
        tool = tool_factory.create_tool_for_runtime(
            {
                "definition_key": definition_key,
                "name": "search",
                "tenant_id": str(actor.tenant_id),
                "org_id": str(actor.org_id),
                "user_id": str(actor.user_id),
            }
        )
        assert tool
        params = {"query": "월요일 자료", **options}
        result = await tool.ainvoke(params)
        assert not sent
        assert "capability_unsupported" in str(result)
        runner = registry.require(definition_key).runner
        assert runner
        with pytest.raises(ResearchSearchError, match="capability_unsupported"):
            await runner(ToolRunContext(params, None, client, actor))
        assert not sent
        assert not await db.scalar(select(func.count()).select_from(ResearchSearchUsage))


async def test_fixed_legacy_connector_does_not_discard_a_model_period(monkeypatch):
    runner = AsyncMock()
    monkeypatch.setattr(registry.require("tavily_search"), "runner", runner)
    tool = tool_factory.create_tool_for_runtime(
        {"definition_key": "tavily_search", "name": "search", "parameters": {"time_range": "month"}}
    )
    assert tool and "time_range" not in tool.args
    result = await tool.ainvoke({"query": "지난주", "time_range": "week"})
    assert result == "capability_unsupported"
    runner.assert_not_awaited()


@pytest.mark.parametrize("definition_key", ["research_search", "tavily_search"])
@pytest.mark.parametrize(
    "field",
    [
        "credential_id",
        "api_key",
        "endpoint",
        "authorization",
        "provider",
        "connection_id",
        "provider_name",
        "api_url",
        "connection_revision",
        "key_id",
        "accountId",
        "X-API-Key",
    ],
)
async def test_search_cannot_silently_drop_a_connection_choice(
    db, actor, monkeypatch, definition_key, field
):
    await permit(db, actor, ["tavily", "searxng"])
    sent = []

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: client)
        for hook in ("run_pre", "run_post", "run_failure"):
            monkeypatch.setattr(tool_factory.hooks, hook, AsyncMock())
        tool = tool_factory.create_tool_for_runtime(
            {
                "definition_key": definition_key,
                "name": "search",
                "tenant_id": str(actor.tenant_id),
                "org_id": str(actor.org_id),
                "user_id": str(actor.user_id),
            }
        )
        assert tool and field not in tool.args
        params = {"query": "public bulletin", field: "not-the-company-account"}
        result = await tool.ainvoke(params)
        assert not sent
        assert "approved organization search connection" in str(result)
        assert params[field] not in str(result)
        runner = registry.require(definition_key).runner
        assert runner
        with pytest.raises(ResearchSearchError, match="approved organization search connection"):
            await runner(ToolRunContext(params, None, client, actor))
        assert not sent
        assert not await db.scalar(select(func.count()).select_from(ResearchSearchUsage))


@pytest.mark.parametrize("definition_key", ["research_search", "tavily_search"])
async def test_unresolved_saved_search_account_never_uses_the_company_key(
    monkeypatch, definition_key
):
    runner = AsyncMock()
    monkeypatch.setattr(registry.require(definition_key), "runner", runner)
    tool = tool_factory.create_tool_for_runtime(
        {
            "definition_key": definition_key,
            "name": "search",
            "credential_id": "8bc18352-7c63-494c-ba00-28b87ddf979e",
            "credentials": None,
        }
    )
    assert tool
    result = await tool.ainvoke({"query": "weather"})
    assert result == "Use the approved organization search connection."
    runner.assert_not_awaited()
