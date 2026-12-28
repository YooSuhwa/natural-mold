from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel

from app.agent_runtime.url_guard import BlockedUrlError, ensure_url_allowed
from app.chat_recovery.review_dispatch import ReviewedDispatch, before_transport
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.guardrails.public_sources import OMITTED, has_signed_link, public_text
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.executors.common import descriptor
from app.tool_gateway.gateway import Gateway, enabled
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.results import refused
from app.tools.risk import builtin_tool_risk

logger = logging.getLogger(__name__)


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


def _search(*, cited: bool = False) -> tuple[BaseTool, Callable[..., Awaitable[Any]]]:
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
            return await self.search(query, **kwargs)

        async def search(self, query: str, **kwargs: Any) -> Any:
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

    tool = ReviewedSearch(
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
    return tool, tool.search


_SCRAPE_MAX_REDIRECTS = 5
_SCRAPE_MAX_BODY_BYTES = 2 * 1024 * 1024


async def _fetch_scrape_response(client: httpx.AsyncClient, url: str) -> tuple[str, bytes, str]:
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


class _PageFailure(str):
    result: ToolResult

    def __new__(cls, result: ToolResult) -> _PageFailure:
        text = super().__new__(cls, result.content)
        text.result = result
        return text


async def scrape_web_page(client: httpx.AsyncClient, url: str, *, cited: bool = False) -> str:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return _PageFailure(
            refused("missing_dependency", "Error: beautifulsoup4 패키지가 설치되지 않았습니다.")
        )

    try:
        final_url, body, encoding = await _fetch_scrape_response(client, url)
    except BlockedUrlError as exc:
        logger.warning("web_scraper blocked a URL")
        return _PageFailure(
            refused("destination_denied", f"Error: 허용되지 않는 주소입니다 — {exc}")
        )
    except httpx.HTTPError as exc:
        status = (
            f" (HTTP {exc.response.status_code})" if isinstance(exc, httpx.HTTPStatusError) else ""
        )
        message = (
            f"Error: 페이지를 읽지 못했습니다{status}. 이 주소는 근거에서 빼고 "
            "제목이나 기관명으로 다시 검색해 확인한 다른 원문을 사용하세요."
        )
        if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
            return _PageFailure(refused("connection_failed", message))
        return _PageFailure(
            ToolResult(
                "timeout" if isinstance(exc, httpx.TimeoutException) else "tool_error",
                message,
                http_status=exc.response.status_code
                if isinstance(exc, httpx.HTTPStatusError)
                else None,
            )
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


@dataclass(frozen=True, slots=True)
class BuiltinExecutor:
    tool: ToolDescriptor
    operation: Callable[..., Awaitable[Any]] = field(repr=False)

    @property
    def kind(self) -> ExecutorKind:
        return "builtin"

    async def describe(self, ctx: ToolCallContext) -> tuple[ToolDescriptor, ...]:
        return (self.tool,)

    async def invoke(
        self,
        ctx: ToolCallContext,
        call: PreparedCall,
        account: Any,
        *,
        deadline: float,
    ) -> ToolResult:
        try:
            async with asyncio.timeout_at(deadline):
                result = await self.operation(**call.arguments)
        except (GateRejected, GraphBubbleUp):
            raise
        except (TimeoutError, httpx.TimeoutException):
            return ToolResult("timeout", "도구 응답 시간이 초과되었습니다.")
        except Exception:
            return ToolResult("tool_error", "웹에서 정보를 가져오지 못했습니다.")
        if isinstance(result, tuple):
            content, artifact = result
            if content == "Private search cancelled.":
                return refused("private_search_cancelled", content)
            return ToolResult("success", content, artifact)
        if isinstance(result, _PageFailure):
            return result.result
        return ToolResult("success", result)


def web_tool(
    key: str,
    ctx: ToolCallContext,
    get_client: Callable[[], httpx.AsyncClient],
    *,
    cited: bool,
) -> BaseTool:
    from app.tools.definitions.web_scraper import PAGE_READER_DESCRIPTION

    if key == "builtin:web_search":
        raw, operation = _search(cited=cited)
    elif key == "builtin:web_scraper":

        async def scrape(url: str) -> str:
            await before_transport()
            return await scrape_web_page(get_client(), url, cited=cited)

        raw = StructuredTool.from_function(
            coroutine=scrape,
            name="web_scraper",
            description=PAGE_READER_DESCRIPTION,
        )
        operation = scrape
    else:
        raise ValueError("unknown_builtin")
    if not enabled("builtin"):
        return raw
    args = raw.get_input_schema()
    if not issubclass(args, BaseModel):
        raise ValueError("invalid_builtin_schema")
    spec = descriptor(
        "builtin",
        key=key,
        name=raw.name,
        source=key,
        description=raw.description,
        schema=args.model_json_schema(),
        risk=builtin_tool_risk(key),
        definition={"cited": cited},
    )
    return GatewayTool(
        spec,
        Gateway(BuiltinExecutor(spec, operation), timeout_seconds=settings.tool_call_timeout),
        ctx,
        args_schema=args,
    )
