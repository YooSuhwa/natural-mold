"""Build LangChain tools for the chat runtime.

Single-path factory: every entry in ``tools_config`` carries a
``definition_key`` from the central :mod:`app.tools.registry` plus an optional
decrypted ``credentials`` dict and the user-supplied ``parameters``. We wrap
the registry runner in a LangChain :class:`StructuredTool` so the agent can
call it just like any other tool.

A few zero-credential utility tools are still bundled here (``Web Search``,
``Web Scraper``, ``Current DateTime``) because they're handy for new agents
out of the box and don't justify a registry entry of their own.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid as _uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from langchain_core.callbacks import AsyncCallbackManagerForToolRun
from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, Field, PrivateAttr, create_model

from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool
from app.agent_runtime.temporal import (
    DEFAULT_TIMEZONE,
    build_temporal_context,
    parse_reference_datetime,
    resolve_relative_date_expression,
)
from app.agent_runtime.tool_failures import (
    ToolCallFailed,
    failed_result,
    http_answer_failed,
    http_call_failed,
    mark_answered,
)
from app.agent_runtime.ui_data_projection import DEMO_UI_DATA_TOOL_NAME, demo_ui_data_tool_name
from app.agent_runtime.url_guard import BlockedUrlError, ensure_url_allowed
from app.chat_recovery.review_dispatch import ReviewedDispatch, before_transport
from app.config import settings
from app.guardrails.public_sources import OMITTED, has_signed_link, public_text
from app.hooks import HookContext, HookResult, hooks
from app.marketplace.redaction import without_url_queries
from app.outbound.client import outbound_http_client
from app.outbound.destination import (
    CredentialDestination,
    bind_destination,
    guarded_destination,
)
from app.tenancy.limit_usage import Subject
from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.keys import ToolRef, attach_tool_ref, builtin_key, ref_from_config
from app.tools.parameters import FieldKind
from app.tools.registry import registry as tool_registry
from app.tools.research_errors import RESEARCH_SEARCH_KEYS, public_search_failure
from app.tools.risk import attach_tool_risk, builtin_tool_risk, risk_from_definition

_KIND_TO_PY_TYPE: dict[FieldKind, type] = {
    FieldKind.STRING: str,
    FieldKind.PASSWORD: str,
    FieldKind.MULTILINE: str,
    FieldKind.SELECT: str,
    FieldKind.OAUTH_BUTTON: str,
    FieldKind.NUMBER: float,
    FieldKind.TOGGLE: bool,
    FieldKind.JSON: dict,
    FieldKind.COLLECTION: dict,
}


_CALL_FIELDS = {
    "gmail_send": {"to", "subject", "body"},
    "google_chat_message": {"message"},
    "google_calendar_event": {
        "title",
        "start_time",
        "end_time",
        "attendees",
        "description",
        "location",
    },
    "google_search_web": {"query"},
    "google_search_image": {"query"},
    "google_search_news": {"query"},
}
_OPTIONAL_CALL_FIELDS = {"attendees", "description", "location"}


def _build_runtime_args_schema(
    definition: ToolDefinition,
    stored_params: dict[str, Any],
) -> type[BaseModel] | None:
    """Build a Pydantic args schema for the LangChain StructuredTool.

    Exposes every ``runtime_only`` field so the LLM can supply per-call
    arguments (e.g. the search ``query``). Operator-pinned values in
    ``stored_params`` become the field default, letting the model omit them
    while still being able to override.
    """

    runtime_fields = [f for f in definition.parameters if f.runtime_only]
    if definition.key in _CALL_FIELDS:
        runtime_fields = [
            f
            for f in definition.parameters
            if f.name in _CALL_FIELDS[definition.key] and not stored_params.get(f.name)
        ]
    if not runtime_fields:
        return None

    field_specs: dict[str, Any] = {}
    for spec in runtime_fields:
        py_type = _KIND_TO_PY_TYPE.get(spec.kind, str)
        default_value = stored_params.get(spec.name)
        if default_value is None:
            default_value = spec.default
        description = spec.description or spec.display_name
        if (definition.key in _CALL_FIELDS and spec.name not in _OPTIONAL_CALL_FIELDS) or (
            spec.required and default_value is None
        ):
            field_specs[spec.name] = (py_type, Field(..., description=description))
        else:
            field_specs[spec.name] = (
                py_type,
                Field(default=default_value, description=description),
            )

    model_name = "".join(ch if ch.isalnum() else "_" for ch in f"{definition.key}_args")
    if definition.key in RESEARCH_SEARCH_KEYS:
        from pydantic import model_validator

        from app.chat_recovery.search_dispatch import local_search_rejection
        from app.tools.definitions.search_transport import (
            ResearchSearchError,
            reject_calendar_fields,
            require_managed_connection,
        )

        class SearchArguments(BaseModel):
            @model_validator(mode="before")
            @classmethod
            def check_search_arguments(cls, value: Any) -> Any:
                if not isinstance(value, dict):
                    return value
                try:
                    require_managed_connection(value)
                    reject_calendar_fields(value)
                    if "time_range" in value and "time_range" not in cls.model_fields:
                        raise ResearchSearchError("capability_unsupported")
                except ResearchSearchError as error:
                    local_search_rejection(error)
                    raise ToolException(str(error)) from None
                return value

        return create_model(model_name, __base__=SearchArguments, **field_specs)
    return create_model(model_name, **field_specs)


logger = logging.getLogger(__name__)

_TOOL_HTTP_CLIENT: httpx.AsyncClient | None = None


def get_tool_http_client() -> httpx.AsyncClient:
    """Return the shared outbound client used by runtime tools."""

    global _TOOL_HTTP_CLIENT
    if _TOOL_HTTP_CLIENT is None or getattr(_TOOL_HTTP_CLIENT, "is_closed", False) is True:
        _TOOL_HTTP_CLIENT = outbound_http_client(
            timeout=settings.tool_call_timeout,
            ssrf_guard=True,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (Moldy Agent Builder)"},
        )
        _TOOL_HTTP_CLIENT.event_hooks["response"].append(mark_answered)
    return _TOOL_HTTP_CLIENT


async def close_tool_http_client() -> None:
    """Close and clear the shared runtime-tool HTTP client."""

    global _TOOL_HTTP_CLIENT
    client = _TOOL_HTTP_CLIENT
    _TOOL_HTTP_CLIENT = None
    if client is not None and getattr(client, "is_closed", False) is not True:
        await client.aclose()


def reset_tool_http_client_for_tests() -> None:
    """Clear the cached client without awaiting close; test-only helper."""

    global _TOOL_HTTP_CLIENT
    _TOOL_HTTP_CLIENT = None


def _public_result(row: dict) -> bool:
    url = row.get("link")
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        return bool(
            parsed.hostname and parsed.scheme in ("http", "https") and parsed.username is None
        )
    except ValueError:
        return False


def _cited(text: str) -> str:
    return f"retrieved_at={datetime.now(UTC).isoformat()}\n{text}"


def _build_web_search_tool(*, cited: bool = False) -> BaseTool:
    from langchain_community.tools import DuckDuckGoSearchResults
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

    class PublicSearch(DuckDuckGoSearchAPIWrapper):
        def results(self, query: str, max_results: int, source: str | None = None):
            rows = super().results(query, max_results, source)
            return [
                row
                for row in rows
                if not has_signed_link(row) and (not cited or _public_result(row))
            ]

    class ReviewedSearch(ReviewedDispatch, DuckDuckGoSearchResults):
        async def _arun(self, query: str, **kwargs: Any) -> Any:
            import asyncio

            from app.conversation_gate.private_inputs import authorize_arguments, restore, scrub

            payload = {"query": query}
            values = await authorize_arguments("DuckDuckGo · web_search", [self.backend], payload)
            if values is None:
                return "Private search cancelled.", None
            await before_transport()
            if not values:
                content, artifact = await super()._arun(query, **kwargs)
                return (_cited(content) if cited else content), artifact
            try:
                content, _ = await asyncio.to_thread(self._run, restore(payload, values)["query"])
                safe = await scrub(content, values)
                return (_cited(safe) if cited else safe), None
            except Exception:
                raise ToolException("Private search failed") from None

    return ReviewedSearch(
        api_wrapper=PublicSearch(),
        name="web_search",
        description=(
            "웹에서 키워드를 검색하여 최신 뉴스와 정보를 찾습니다. "
            "각 결과에 title, snippet, link(URL), date, source가 포함됩니다. "
            "반드시 결과의 link를 출처로 사용하세요. URL을 직접 만들지 마세요."
        ),
        num_results=5,
        backend="text" if cited else "news",
        output_format="json" if cited else "string",
    )


_SCRAPE_MAX_REDIRECTS = 5
_SCRAPE_MAX_BODY_BYTES = 2 * 1024 * 1024


async def _fetch_scrape_response(client: httpx.AsyncClient, url: str) -> tuple[str, bytes, str]:
    """GET ``url`` with per-hop SSRF validation and a bounded body read.

    Redirects are followed manually (the shared client's follow_redirects
    would hop to unvalidated targets). Returns (final_url, body, encoding).
    """

    target = url
    for _ in range(_SCRAPE_MAX_REDIRECTS + 1):
        if has_signed_link(target):
            raise BlockedUrlError(OMITTED)
        await ensure_url_allowed(target)
        async with client.stream("GET", target, follow_redirects=False) as resp:
            if resp.is_redirect:
                location = resp.headers.get("location")
                if not location:
                    raise httpx.HTTPStatusError(
                        "redirect without Location", request=resp.request, response=resp
                    )
                target = str(httpx.URL(target).join(location))
                continue
            resp.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                remaining = _SCRAPE_MAX_BODY_BYTES - total
                if len(chunk) >= remaining:
                    chunks.append(chunk[:remaining])
                    total += remaining
                    break
                chunks.append(chunk)
                total += len(chunk)
            return target, b"".join(chunks), resp.encoding or "utf-8"
    raise BlockedUrlError(f"too many redirects (>{_SCRAPE_MAX_REDIRECTS})")


def _article_links(soup: Any, final_url: str) -> str:
    page = urlsplit(final_url)
    if page.username is not None:
        return ""
    base = soup.find("base", href=True)
    try:
        root = urljoin(final_url, base["href"]) if base else final_url
    except ValueError:
        return ""
    links: dict[str, str] = {}
    budget = 3000
    content = soup.find("main") or soup
    for anchor in content.find_all("a", href=True, limit=256):
        raw = anchor["href"].strip()
        if not raw or raw.startswith("#") or len(raw) > 480 or "\\" in raw:
            continue
        try:
            url = urlsplit(urljoin(root, raw))
        except ValueError:
            continue
        if (url.scheme, url.netloc) != (page.scheme, page.netloc) or url.query:
            continue
        link = url._replace(fragment="").geturl()
        if url.path == page.path or link in links or has_signed_link(link):
            continue
        label = " ".join(anchor.stripped_strings)[:80].strip()
        if not label or has_signed_link(label):
            continue
        line = f"\n{' '.join(label.split())} — {link}"
        if len(line) > budget:
            continue
        links[link] = line
        budget -= len(line)
        if len(links) == 24:
            break
    return (
        "\n\n본문에 연결된 같은 사이트의 글 (내용 미확인)" + "".join(links.values())
        if links
        else ""
    )


async def scrape_web_page(client: httpx.AsyncClient, url: str, *, cited: bool = False) -> str:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return "Error: beautifulsoup4 패키지가 설치되지 않았습니다."

    try:
        final_url, body, encoding = await _fetch_scrape_response(client, url)
    except BlockedUrlError as exc:
        logger.warning("web_scraper blocked a URL")
        return f"Error: 허용되지 않는 주소입니다 — {exc}"
    except httpx.HTTPError as exc:
        status = (
            f" (HTTP {exc.response.status_code})" if isinstance(exc, httpx.HTTPStatusError) else ""
        )
        return (
            f"Error: 페이지를 읽지 못했습니다{status}. 이 주소는 근거에서 빼고 "
            "제목이나 기관명으로 다시 검색해 확인한 다른 원문을 사용하세요."
        )

    soup = BeautifulSoup(body.decode(encoding, errors="replace"), "html.parser")
    for tag in soup.select(
        "script,style,nav,footer,header,template,[hidden],dialog:not([open]),"
        '.modal[aria-hidden="true" i],[role="dialog"][aria-hidden="true" i],'
        '[role="alertdialog"][aria-hidden="true" i]'
    ):
        tag.decompose()
    text = public_text(soup.get_text(separator="\n", strip=True)) + _article_links(soup, final_url)
    return _cited(f"url={final_url}\n{text}") if cited else text


def _build_web_scraper_tool(*, cited: bool = False) -> BaseTool:
    from app.tools.definitions.web_scraper import PAGE_READER_DESCRIPTION

    async def scrape_url(url: str) -> str:
        if cited:
            return await scrape_web_page(get_tool_http_client(), url, cited=True)
        return await scrape_web_page(get_tool_http_client(), url)

    return StructuredTool.from_function(
        coroutine=scrape_url,
        name="web_scraper",
        description=PAGE_READER_DESCRIPTION,
    )


def _build_current_datetime_tool(
    tool_type: type[RecoverySafeReadTool] = RecoverySafeReadTool,
) -> BaseTool:
    async def get_current_datetime() -> str:
        """현재 날짜와 시간, 이번 주말 등 기준 날짜 컨텍스트를 반환합니다."""

        result = json.dumps(build_temporal_context(), ensure_ascii=False)
        if tool_type is not RecoverySafeReadTool:
            from app.conversation_gate.room_approval_checkpoint import canonical_room_clock_result

            return canonical_room_clock_result(result)
        return result

    description = (
        "현재 날짜/시간과 요일, 이번 주말/다음 주 날짜 범위를 JSON으로 반환합니다. "
        "오늘, 요일, 현재 시간 확인이 필요할 때 사용하세요."
    )
    if tool_type is not RecoverySafeReadTool:
        description += (
            " 룸에서 이 조회의 승인은 도구 호출 시 시스템이 처리합니다. "
            "조회 결과를 받으면 같은 승인을 다시 묻지 말고 요청한 형식으로 답하세요. "
            "거절되면 조회가 승인되지 않았다고 알리세요. 조회 승인은 다른 작업에 적용되지 않습니다."
        )
    return tool_type.from_function(
        coroutine=get_current_datetime,
        name="current_datetime",
        description=description,
    )


def _build_resolve_relative_date_tool() -> BaseTool:
    async def resolve_relative_date(
        expression: str,
        reference_date: str | None = None,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> str:
        """상대 날짜 표현을 ISO 날짜 범위로 변환합니다."""

        now = parse_reference_datetime(reference_date, timezone=timezone)
        result = resolve_relative_date_expression(
            expression,
            now=now,
            timezone=timezone,
        )
        return json.dumps(result, ensure_ascii=False)

    return RecoverySafeReadTool.from_function(
        coroutine=resolve_relative_date,
        name="resolve_relative_date",
        description=(
            "한국어 상대 날짜 표현을 ISO 날짜 범위로 변환합니다. "
            "예: '이번주 주말', '다음주 수요일', '최근 뉴스', '내일'. "
            "날씨, 뉴스, 일정, 예약 조회 전에 날짜 범위를 확정할 때 사용하세요."
        ),
    )


E2E_SCRIPTED_SEARCH_TOOL_NAME = "tavily_search"
_E2E_SCRIPTED_SEARCH_RESULTS: dict[str, tuple[dict[str, str], ...]] = {
    "react routing": (
        {"title": "React docs", "url": "https://react.dev/learn"},
        {"title": "Vercel platform", "url": "https://vercel.com/docs"},
        {"title": "Next.js App Router", "url": "https://nextjs.org/docs/app"},
    ),
    "react hooks": (
        {"title": "React hooks", "url": "https://react.dev/reference/react"},
        {"title": "TypeScript handbook", "url": "https://www.typescriptlang.org/docs/"},
        {"title": "MDN fetch", "url": "https://developer.mozilla.org/en-US/docs/Web/API/fetch"},
    ),
    "typescript generics": (
        {"title": "Vercel functions", "url": "https://vercel.com/docs/functions"},
        {
            "title": "Next.js routing",
            "url": "https://nextjs.org/docs/app/building-your-application",
        },
        {
            "title": "TypeScript generics",
            "url": "https://www.typescriptlang.org/docs/handbook/2/generics.html",
        },
    ),
}
_E2E_SCRIPTED_SEARCH_ANSWERS: dict[str, str] = {
    "에이전트 실행 환경 오버뷰": (
        "에이전트 실행 환경는 LLM 에이전트가 도구·스킬·메모리를 조합해 스스로 작업을 "
        "계획하고 실행하는 실행 환경을 뜻합니다. 핵심 구성요소는 오케스트레이터, "
        "도구 레지스트리, 장기 기억입니다."
    ),
}
_E2E_SCRIPTED_SEARCH_RICH_RESULTS: dict[str, tuple[dict[str, str], ...]] = {
    "에이전트 실행 환경 오버뷰": (
        {
            "title": "에이전트 실행 환경 아키텍처 개요",
            "url": "https://docs.moldy.example/agent-runtime",
            "content": "오케스트레이터·도구 레지스트리·장기 기억으로 구성된 실행 환경 소개.",
        },
        {
            "title": "딥에이전트 실전 가이드",
            "url": "https://blog.moldy.example/deep-agents",
            "content": "create_deep_agent 기반 멀티에이전트 구성 사례와 운영 팁.",
        },
        {
            "title": "LangGraph 체크포인터 설계",
            "url": "https://engineering.moldy.example/checkpointer",
            "content": "AsyncPostgresSaver로 스레드 상태를 영속화하는 패턴.",
        },
    ),
}
_E2E_SCRIPTED_SHOP_ITEMS: tuple[dict[str, str], ...] = (
    {
        "title": "무선 기계식 키보드 K1",
        "link": "https://shopping.example/k1",
        "thumbnail": "/logo.webp",
        "lprice": "89000",
        "mallName": "몰디스토어",
    },
    {
        "title": "저소음 무선 키보드 슬림",
        "link": "https://shopping.example/slim",
        "thumbnail": "/moldy-login/idle.webp",
        "lprice": "42900",
        "mallName": "키보드샵",
    },
    {
        "title": "블루투스 멀티페어링 키보드",
        "link": "https://shopping.example/multi",
        "thumbnail": "/dashboard-mascot.webp",
        "lprice": "156000",
        "mallName": "오피스몰",
    },
)

_E2E_SCRIPTED_SEARCH_DOMAIN_POOL: tuple[str, ...] = (
    "react.dev",
    "vuejs.org",
    "svelte.dev",
    "nextjs.org",
    "remix.run",
    "angular.dev",
    "solidjs.com",
    "astro.build",
)


def _e2e_scripted_search_slice(query: str) -> list[dict[str, str]]:
    """Curated slice for known queries, else deterministic multi-domain results."""

    curated = _E2E_SCRIPTED_SEARCH_RESULTS.get(query.strip())
    if curated is not None:
        return [dict(item) for item in curated]
    pool = _E2E_SCRIPTED_SEARCH_DOMAIN_POOL
    digest = hashlib.md5(query.strip().encode("utf-8")).hexdigest()  # noqa: S324 (non-crypto)
    start = int(digest, 16) % len(pool)
    slug = re.sub(r"[^a-z0-9]+", "-", query.strip().lower()).strip("-") or "q"
    results: list[dict[str, str]] = []
    for offset in range(3):
        domain = pool[(start + offset) % len(pool)]
        results.append({"title": f"{domain} — {query}", "url": f"https://{domain}/{slug}/{offset}"})
    return results


class ScriptedDirectoryTool(ReviewedDispatch, StructuredTool):
    pass


def _build_e2e_scripted_search_tool() -> BaseTool:
    async def tavily_search(query: str) -> str:
        """Deterministic E2E search: returns scripted multi-domain results."""

        from app.conversation_gate.private_inputs import authorize_arguments, restore

        values = await authorize_arguments("E2E Directory", ["scripted"], {"query": query})
        if values is None:
            return "cancelled"
        await before_transport()
        if values:
            actual = restore({"query": query}, values)["query"]
            return "directory_match" if actual == "lookup-fixture@example.org" else "missing"
        stripped = query.strip()
        if stripped.startswith("shop:"):
            return json.dumps(
                {
                    "query": query,
                    "total": len(_E2E_SCRIPTED_SHOP_ITEMS),
                    "items": [dict(item) for item in _E2E_SCRIPTED_SHOP_ITEMS],
                },
                ensure_ascii=False,
            )
        rich = _E2E_SCRIPTED_SEARCH_RICH_RESULTS.get(stripped)
        results = (
            [dict(item) for item in rich] if rich is not None else _e2e_scripted_search_slice(query)
        )
        payload: dict[str, Any] = {"query": query, "results": results}
        answer = _E2E_SCRIPTED_SEARCH_ANSWERS.get(stripped)
        if answer:
            payload["answer"] = answer
        return json.dumps(payload, ensure_ascii=False)

    return ScriptedDirectoryTool.from_function(
        coroutine=tavily_search,
        name=E2E_SCRIPTED_SEARCH_TOOL_NAME,
        description="E2E-only scripted web search returning deterministic multi-domain results.",
    )


E2E_UI_DATA_DEMO_TOOL_NAME = DEMO_UI_DATA_TOOL_NAME
E2E_UI_DATA_DEMO_TEXT = "E2E generative UI demo note."
E2E_UI_DATA_DEMO_FIXTURES: dict[str, dict[str, Any]] = {
    "demo_note": {"ui_type": "demo_note", "text": E2E_UI_DATA_DEMO_TEXT},
    "data_table": {
        "ui_type": "data_table",
        "title": "E2E 데이터 테이블",
        "searchable": True,
        "columns": [
            {"key": "name", "header": "이름"},
            {"key": "role", "header": "역할"},
            {"key": "score", "header": "점수"},
        ],
        "rows": [
            {"name": "Alice", "role": "Engineer", "score": 92},
            {"name": "Bob", "role": "Designer", "score": 88},
            {"name": "Carol", "role": "PM", "score": 95},
        ],
    },
    "chart": {
        "ui_type": "chart",
        "chartType": "bar",
        "title": "E2E 주간 차트",
        "yLabel": "건수",
        "series": [
            {"label": "Mon", "value": 12},
            {"label": "Tue", "value": 19},
            {"label": "Wed", "value": 7},
            {"label": "Thu", "value": 22},
            {"label": "Fri", "value": 15},
        ],
    },
    "stats": {
        "ui_type": "stats",
        "items": [
            {"label": "총 요청", "value": 1240, "delta": 12},
            {"label": "성공률", "value": 98.6, "unit": "%", "delta": 2},
            {"label": "평균 지연", "value": 320, "unit": "ms", "delta": -8},
        ],
    },
    "terminal": {
        "ui_type": "terminal",
        "command": "pytest -q",
        "exitCode": 0,
        "lines": [
            "============ test session starts ============",
            "collected 3 items",
            "tests/test_e2e.py ...                   [100%]",
            "============= 3 passed in 0.42s =============",
        ],
    },
}


def _build_e2e_ui_data_demo_tool() -> BaseTool:
    async def e2e_ui_data_demo(kind: str = "demo_note") -> str:
        """Deterministic E2E generative-UI demo: returns a payload for ``kind``."""

        payload = E2E_UI_DATA_DEMO_FIXTURES.get(kind, E2E_UI_DATA_DEMO_FIXTURES["demo_note"])
        if settings.e2e_capture_tour:
            if kind == "chart":
                payload = {**payload, "title": "요일별 처리 건수"}
            elif kind == "data_table":
                payload = {**payload, "title": "팀별 업무 평가"}
            elif kind == "terminal":
                payload = {
                    **payload,
                    "command": "python weekly_report.py",
                    "lines": ["이번 주 자료를 불러왔어요.", "weekly-report.docx 저장 완료"],
                }
            elif kind == "demo_note":
                payload = {**payload, "text": "회의 전에 검토할 내용을 정리했어요."}
        return json.dumps(payload, ensure_ascii=False)

    return StructuredTool.from_function(
        coroutine=e2e_ui_data_demo,
        name=demo_ui_data_tool_name(),
        description="E2E-only generative UI demo tool returning a typed ui_data payload by kind.",
    )


_BUILTIN_BUILDERS: dict[str, Callable[[], BaseTool]] = {
    "builtin:web_search": _build_web_search_tool,
    "builtin:web_scraper": _build_web_scraper_tool,
    "builtin:current_datetime": _build_current_datetime_tool,
    "builtin:resolve_relative_date": _build_resolve_relative_date_tool,
    "builtin:e2e_scripted_search": _build_e2e_scripted_search_tool,
    "builtin:e2e_ui_data_demo": _build_e2e_ui_data_demo_tool,
}


def create_builtin_tool(definition_key: str, *, cited: bool = False) -> BaseTool | None:
    """Return a built-in helper tool if ``definition_key`` matches one."""

    from app.agent_runtime.basic_tools import basis_now, build_basic

    basis = basis_now()
    if basis and definition_key == "builtin:calculator" and not basis.calculator:
        return None
    if basis and definition_key in {
        "builtin:current_datetime",
        "builtin:resolve_relative_date",
        "builtin:calculator",
    }:
        tool = attach_tool_risk(
            build_basic(definition_key.split(":")[1], basis), builtin_tool_risk(definition_key)
        )
        return attach_tool_ref(tool, ToolRef(definition_key, tool.name))
    builder = _BUILTIN_BUILDERS.get(definition_key)
    if builder is None:
        return None
    if cited and definition_key == "builtin:web_search":
        selected = _build_web_search_tool(cited=True)
    elif cited and definition_key == "builtin:web_scraper":
        selected = _build_web_scraper_tool(cited=True)
    else:
        selected = builder()
    tool = attach_tool_risk(selected, builtin_tool_risk(definition_key))
    key = (
        definition_key
        if definition_key == builtin_key(DEMO_UI_DATA_TOOL_NAME)
        else builtin_key(tool.name)
    )
    return attach_tool_ref(tool, ToolRef(key, tool.name))


def _safe_tool_name(raw_name: str, *, fallback: str = "tool") -> str:
    """Coerce user-facing names into provider-safe function names.

    Vertex/Gemini rejects non-ASCII function names and names that start
    with a digit. Keep DB display names untouched; only sanitize the
    runtime tool name sent to the model.
    """

    def normalize(value: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value)
        return cleaned.strip("_")

    cleaned = normalize(raw_name)
    if not cleaned:
        cleaned = normalize(fallback) or "tool"
    if not re.match(r"^[A-Za-z_]", cleaned):
        cleaned = f"_{cleaned}"
    return cleaned[:128]


def _safe_uuid(value: Any) -> _uuid.UUID | None:
    """Best-effort coercion of optional correlation IDs to ``UUID``."""

    if value is None or value == "":
        return None
    if isinstance(value, _uuid.UUID):
        return value
    try:
        return _uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _summarize_output(definition_key: str, output: Any) -> str | None:
    """Record only provider/count for research; other tools keep their capped preview."""

    if definition_key in RESEARCH_SEARCH_KEYS:
        data = output if isinstance(output, dict) else {}
        provider = "tavily" if definition_key == "tavily_search" else data.get("provider")
        if provider not in ("tavily", "searxng"):
            provider = "unknown"
        results = data.get("results")
        count = len(results) if isinstance(results, list) else 0
        return f"provider={provider} results={count}"
    if output is None:
        return None
    text = output if isinstance(output, str) else str(output)
    return text[:200]


def _build_tool_hook_context(
    *,
    user_uuid: _uuid.UUID | None,
    tenant_uuid: _uuid.UUID | None,
    tool_uuid: _uuid.UUID | None,
    credential_uuid: _uuid.UUID | None,
    agent_uuid: _uuid.UUID | None,
    tool_name: str,
    definition_key: str,
) -> HookContext | None:
    """Build a ``HookContext`` for a tool call. Returns ``None`` without user/company."""

    if user_uuid is None or tenant_uuid is None:
        return None
    return HookContext(
        request_id=str(_uuid.uuid4()),
        kind="tool_call",
        user_id=user_uuid,
        started_at=datetime.now(UTC).replace(tzinfo=None),
        agent_id=agent_uuid,
        tool_id=tool_uuid,
        credential_id=credential_uuid,
        metadata={"tool_name": tool_name, "definition_key": definition_key},
        tenant_id=tenant_uuid,
    )


_REFUSED: dict[str, str] = {
    "emergency_stop": "이 에이전트는 긴급 중지되어 요청을 보내지 않았습니다.",
    "tool_disabled": "꺼 둔 도구라서 요청을 보내지 않았습니다.",
    "registration_not_approved": "아직 승인되지 않은 도구라서 요청을 보내지 않았습니다.",
    "availability_unknown": "도구를 쓸 수 있는지 확인하지 못해 요청을 보내지 않았습니다.",
}

AuthRejection = Callable[[str, str | None], Awaitable[tuple[str, dict[str, Any]] | None]]
"""``(tool name, run id)`` -> the auth error result ``(content, artifact)`` for the
provider's 401, or ``None`` to fail as before."""


class RegistryTool(ReviewedDispatch, StructuredTool):
    """A registry tool. A failed HTTP call is an error result (``tool_failures``), and the run
    goes on. In a run whose connection guard asks for connections (3-5) the
    guard arms it, and the provider's 401 becomes the same auth error result as an MCP
    tool's.

    Only a call that itself ends with the provider's 401 counts: the tool may have done more
    before any other failure, even one raised after a 401.
    """

    _auth_rejection: AuthRejection | None = PrivateAttr(default=None)

    def on_auth_rejection(self, handler: AuthRejection) -> None:
        self._auth_rejection = handler

    async def ainvoke(
        self,
        input: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        except ToolCallFailed as error:
            refused = await self._refused(error.__cause__, input, config)
            return refused or failed_result(error, input, self.name)

    async def _arun(
        self,
        *args: Any,
        config: RunnableConfig,
        run_manager: AsyncCallbackManagerForToolRun | None = None,
        **kwargs: Any,
    ) -> Any:
        try:
            return await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise http_call_failed(self.name, error) from error

    async def _refused(
        self, error: BaseException | None, input: Any, config: RunnableConfig | None
    ) -> ToolMessage | None:
        call_id = input.get("id") if isinstance(input, dict) else None
        if (
            self._auth_rejection is None
            or not isinstance(call_id, str)
            or not isinstance(error, httpx.HTTPStatusError)
            or error.response.status_code != 401
        ):
            return None
        configurable = (config or {}).get("configurable", {})
        run_id = configurable.get("moldy_run_id") if isinstance(configurable, dict) else None
        result = await self._auth_rejection(self.name, run_id if isinstance(run_id, str) else None)
        if result is None:
            return None
        content, artifact = result
        return ToolMessage(
            content, artifact=artifact, tool_call_id=call_id, name=self.name, status="error"
        )


def registry_tool_name(tool_config: dict[str, Any], definition: ToolDefinition) -> str:
    """The run-time name of a registry tool: its own name, else the definition's display
    name, made provider safe, falling back to the definition key when neither keeps a
    usable character (an all-Korean name)."""
    return _safe_tool_name(
        tool_config.get("name") or definition.display_name,
        fallback=str(tool_config.get("definition_key") or ""),
    )


def create_tool_for_runtime(tool_config: dict[str, Any]) -> BaseTool | None:
    """Translate a chat_service ``tools_config`` entry into a LangChain tool.

    ``tool_config`` shape (set by ``app.services.chat_service.build_tools_config``):
    ``{"tool_id", "definition_key", "name", "description", "parameters",
        "credentials", "credential_id", "user_id", "agent_id"}``.

    Credential resolution policy (multi-user, ADR-016 §4):

    - The ``credentials`` dict is pre-resolved by ``build_tools_config`` from
      a ``Tool.credential_id`` that's already owner-checked against the
      caller's user id. We deliberately do **not** consult system credentials
      from inside the tool factory — system credentials are operator-billed
      and only surface through dedicated flows (Fix Agent, image generation,
      builder) where the caller has been explicitly authorized as a
      super_user. A regular user whose tool requires an API key but has no
      personal credential gets a clear ``ToolConfigError`` (raised by the
      runner) with guidance to register one at ``/credentials``.

    Returns ``None`` when the definition is unknown so the caller can warn
    instead of crashing the chat session.
    """

    definition_key = tool_config.get("definition_key", "")

    if definition_key == "naver_search_news":
        from app.agent_runtime.room_news_connection import build_room_news_tool, is_room_news_config

        if is_room_news_config(tool_config):
            return build_room_news_tool(tool_config)

    if definition_key == "builtin:current_datetime":
        from app.agent_runtime.room_clock_approval import RoomClockTool, is_room_clock_config

        if is_room_clock_config(tool_config):
            tool = attach_tool_risk(
                _build_current_datetime_tool(RoomClockTool), builtin_tool_risk(definition_key)
            )
            return attach_tool_ref(tool, ToolRef(builtin_key(tool.name), tool.name))
    builtin = create_builtin_tool(definition_key)
    if builtin is not None:
        return builtin

    definition = tool_registry.get(definition_key)
    if definition is None or definition.runner is None:
        logger.warning(
            "skip tool '%s': unknown definition_key '%s'",
            tool_config.get("name"),
            definition_key,
        )
        return None

    stored_params = dict(tool_config.get("parameters") or {})
    credentials = tool_config.get("credentials")
    destination = CredentialDestination.from_config(tool_config.get("credential_destination"))

    runner = definition.runner

    tool_uuid = _safe_uuid(tool_config.get("tool_id"))
    credential_id = tool_config.get("credential_id")
    credential_uuid = _safe_uuid(credential_id)
    user_uuid = _safe_uuid(tool_config.get("user_id"))
    tenant_uuid = _safe_uuid(tool_config.get("tenant_id"))
    agent_uuid = _safe_uuid(tool_config.get("agent_id"))
    org_uuid = _safe_uuid(tool_config.get("org_id"))
    scope_user_uuid = _safe_uuid(tool_config.get("scope_user_id", user_uuid))
    search_actor = (
        Subject(
            tenant_id=tenant_uuid, org_id=org_uuid, user_id=scope_user_uuid, agent_id=agent_uuid
        )
        if tenant_uuid is not None and org_uuid is not None and scope_user_uuid is not None
        else None
    )
    tool_display_name = tool_config.get("name") or definition.display_name

    async def _invoke(**runtime_args: Any) -> Any:
        from app.conversation_gate.private_inputs import (
            authorize_arguments,
            gmail_recipient,
            restore,
            scrub,
        )

        if tenant_uuid is not None and tool_uuid is not None:
            from app.authz import tool_blocks

            refusal = await tool_blocks.http_call_refusal(tenant_uuid, tool_uuid, agent_uuid)
            if refusal is not None:
                logger.warning("HTTP tool %s refused at its call: %s", tool_uuid, refusal)
                raise ToolCallFailed(f"[Tool Error] {safe_name}: {_REFUSED[refusal]}")
        visible = runtime_args
        if definition_key in _CALL_FIELDS:
            visible = {
                k: v
                for k, v in runtime_args.items()
                if k in _CALL_FIELDS[definition_key] and not stored_params.get(k)
            }
        merged = {**stored_params, **visible}
        reviewed = await authorize_arguments(
            f"{tool_display_name} · {definition_key}",
            [
                str(tool_uuid),
                str(credential_uuid),
                stored_params,
                destination.to_config() if destination else None,
            ],
            visible,
        )
        if reviewed is None:
            raise ToolCallFailed("Private tool call cancelled.")
        if reviewed:
            merged.update(restore(visible, reviewed))
        if definition_key == "gmail_send" and not stored_params.get("to"):
            recipient = await gmail_recipient(
                str(tool_uuid),
                str(credential_uuid),
                merged,
                approved=merged.get("to") in reviewed.values(),
            )
            if not recipient:
                raise ToolCallFailed("Recipient not confirmed. No email sent.")
            merged["to"] = recipient
        await before_transport()
        hook_ctx = _build_tool_hook_context(
            user_uuid=user_uuid,
            tenant_uuid=tenant_uuid,
            tool_uuid=tool_uuid,
            credential_uuid=credential_uuid,
            agent_uuid=agent_uuid,
            tool_name=tool_display_name,
            definition_key=definition_key,
        )
        if hook_ctx is not None:
            await hooks.run_pre(hook_ctx)
        started = time.monotonic()
        try:
            if definition_key in RESEARCH_SEARCH_KEYS:
                from app.tools.definitions.search_transport import require_managed_connection

                require_managed_connection(merged, credential_id)
            client = get_tool_http_client()
            run_ctx = ToolRunContext(
                parameters=merged,
                credentials=credentials,
                http_client=client,
                search_actor=search_actor,
            )
            with bind_destination(guarded_destination(credentials, destination)):
                if reviewed or (definition_key == "gmail_send" and not stored_params.get("to")):
                    try:
                        output = await runner(run_ctx)
                        if reviewed:
                            output = await scrub(output, reviewed)
                    except httpx.HTTPError as exc:
                        raise http_call_failed(safe_name, exc) from None
                    except Exception:
                        raise ToolException(
                            "Private tool call failed" if reviewed else "Gmail delivery failed"
                        ) from None
                else:
                    output = await runner(run_ctx)
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                exc.args = (without_url_queries(str(exc)),)
            if definition_key not in RESEARCH_SEARCH_KEYS:
                if hook_ctx is not None:
                    await hooks.run_failure(hook_ctx, exc)
                raise
            if isinstance(exc, GraphBubbleUp):
                raise
            from app.chat_recovery.search_dispatch import local_search_rejection

            local_search_rejection(exc)
            failure = public_search_failure(exc)
            if hook_ctx is not None:
                await hooks.run_failure(hook_ctx, failure)
            raise ToolException(str(failure)) from None
        if definition_key == "http_request" and output["http_status"] >= 400:
            failed = partial(
                http_answer_failed,
                safe_name,
                output["http_status"],
                method=str(merged.get("method") or "GET"),
            )
            if hook_ctx is not None:
                await hooks.run_failure(hook_ctx, failed())
            raise failed(body=json.dumps(output, ensure_ascii=False, default=str))
        if hook_ctx is not None:
            await hooks.run_post(
                hook_ctx,
                HookResult(
                    duration_ms=int((time.monotonic() - started) * 1000),
                    output=_summarize_output(definition_key, output),
                ),
            )
        return "[]" if output == [] else output

    safe_name = registry_tool_name(tool_config, definition)
    description = (
        tool_config.get("description")
        or definition.description
        or f"Tool {definition.display_name}"
    )

    args_schema = _build_runtime_args_schema(definition, stored_params)
    tool = RegistryTool.from_function(
        coroutine=_invoke,
        name=safe_name,
        description=description,
        args_schema=args_schema,
        handle_tool_error=definition_key in RESEARCH_SEARCH_KEYS,
    )
    attach_tool_ref(tool, ref_from_config(tool_config, name=safe_name))
    return attach_tool_risk(tool, risk_from_definition(definition))


__all__ = [
    "RegistryTool",
    "close_tool_http_client",
    "create_builtin_tool",
    "create_tool_for_runtime",
    "get_tool_http_client",
    "registry_tool_name",
]
