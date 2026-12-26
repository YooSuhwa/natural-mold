"""SEC-1 — web_scraper SSRF guard regression tests (network-free).

DNS is either avoided (IP-literal URLs), served from the hosts file
(``localhost``), or monkeypatched (``url_guard._resolve_host``); HTTP goes
through ``httpx.MockTransport``.
"""

from __future__ import annotations

import httpx
import pytest

from app.agent_runtime import tool_factory, url_guard
from app.agent_runtime.tool_factory import _build_web_scraper_tool
from app.agent_runtime.url_guard import BlockedUrlError, ensure_url_allowed

PUBLIC_IP = "93.184.216.34"


async def _run_scraper(monkeypatch: pytest.MonkeyPatch, handler, url: str) -> str:
    """Invoke the scraper tool against a MockTransport-backed client."""

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: client)
        tool = _build_web_scraper_tool()
        result = await tool.ainvoke({"url": url})
        assert isinstance(result, str)
        return result


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8001/api/credentials",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "file:///etc/passwd",
        "ftp://93.184.216.34/",
        "http://",
    ],
)
async def test_ensure_url_allowed_blocks(url: str) -> None:
    with pytest.raises(BlockedUrlError):
        await ensure_url_allowed(url)


async def test_ensure_url_allowed_blocks_localhost_hostname() -> None:
    """Hostname path: localhost resolves (hosts file) to loopback → blocked."""

    with pytest.raises(BlockedUrlError):
        await ensure_url_allowed("http://localhost:8001/")


async def test_ensure_url_allowed_blocks_private_dns_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, port: int) -> list[str]:
        return ["10.0.0.7"]

    monkeypatch.setattr(url_guard, "_resolve_host", fake_resolve)
    with pytest.raises(BlockedUrlError):
        await ensure_url_allowed("http://internal.example.com/")


async def test_ensure_url_allowed_accepts_public(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_resolve(host: str, port: int) -> list[str]:
        return [PUBLIC_IP]

    monkeypatch.setattr(url_guard, "_resolve_host", fake_resolve)
    await ensure_url_allowed("https://example.com/page")
    await ensure_url_allowed(f"http://{PUBLIC_IP}/page")


async def test_scraper_blocks_metadata_url_without_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text="<html>secret</html>")

    result = await _run_scraper(monkeypatch, handler, "http://169.254.169.254/latest/")
    assert result.startswith("Error: 허용되지 않는 주소입니다")
    assert calls == []


async def test_scraper_blocks_redirect_to_private(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/start")
    assert result.startswith("Error: 허용되지 않는 주소입니다")
    assert len(calls) == 1


async def test_scraper_follows_public_redirect_and_extracts_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(301, headers={"location": f"http://{PUBLIC_IP}/final"})
        return httpx.Response(
            200,
            text="<html><script>evil()</script><body><p>본문 텍스트</p></body></html>",
        )

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/start")
    assert "본문 텍스트" in result
    assert "evil" not in result


async def test_scraper_gives_up_after_max_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": f"http://{PUBLIC_IP}/again"})

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/start")
    assert result.startswith("Error: 허용되지 않는 주소입니다")
    assert "redirect" in result


async def test_scraper_caps_body_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.tool_gateway.executors.builtin._SCRAPE_MAX_BODY_BYTES", 64)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><p>" + "가" * 10_000 + "</p></html>")

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/big")
    assert not result.startswith("Error:")
    assert len(result) < 200


async def test_scraper_keeps_evidence_beyond_4000_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = "본문 " * 4_000
    evidence = "최종 통계 241건"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=f"<main><p>{body}</p><p>{evidence}</p></main><footer>제외</footer>",
        )

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/report")
    assert result == f"{body.strip()}\n{evidence}"


async def test_catalog_scraper_uses_the_same_guard_and_body_as_chat() -> None:
    from app.tools.definitions import web_scraper
    from app.tools.domain import ToolRunContext
    from app.tools.registry import registry

    assert registry.require("builtin:web_scraper") is web_scraper
    assert web_scraper.runner
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text="<main>" + "빛" * 4500 + "끝</main>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ctx = ToolRunContext({"url": "http://127.0.0.1/"}, None, client)
        assert (await web_scraper.runner(ctx)).startswith("Error:")
        ctx.parameters["url"] = f"https://{PUBLIC_IP}/sky"
        assert await web_scraper.runner(ctx) == "빛" * 4500 + "끝"
        assert calls == [ctx.parameters["url"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [404, 410, 503])
async def test_unavailable_public_article_gives_safe_recovery_without_url_or_response_body(
    monkeypatch, code
):
    from app.tools.definitions import web_scraper

    result = await _run_scraper(
        monkeypatch,
        lambda req: httpx.Response(code, text="private response"),
        f"https://{PUBLIC_IP}/old?key=private",
    )
    assert result.startswith("Error:") and str(code) in result and "private" not in result
    assert "근거" in result and "검색" in result
    for desc in (_build_web_scraper_tool().description, web_scraper.description):
        assert "추측" in desc and "주소" in desc


async def test_scraper_omits_signed_download_without_losing_public_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<p>원문</p><p>https://media.example/?X-Amz-Security-Token=ephemeral</p>"
                "<p>https://example.org/?date=2027</p><p>한국 시간</p>"
            ),
        )

    text = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/")
    assert "원문" in text and "한국 시간" in text and "?date=2027" in text
    assert "ephemeral" not in text


async def test_signed_public_link_is_never_fetched_or_echoed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("signed link was sent")

    url = f"http://{PUBLIC_IP}/?%58-amz-credential=ephemeral"
    text = await _run_scraper(monkeypatch, handler, url)
    assert "인증" in text and "ephemeral" not in text


async def test_reader_keeps_real_article_links_after_redirect_without_fetching_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/guides/list/"})
        return httpx.Response(
            200,
            text=(
                "<div><a href='/account'>계정</a></div><main>"
                "<p>가이드</p><a href='../night/#a'>별 관측</a><a href='../night/'>다시 보기</a>"
                "<a href='#intro'>소개</a><a href='//thirdparty.example/skip'>광고</a>"
                "<a href='http://[invalid'>잘못된 링크</a>"
                "<a href='/key?X-Amz-Credential=secret'>문서</a>"
                "<a href='/key?session=private'>계정</a>"
                "<a href='javascript:alert(1)'>코드</a>"
                f"<a href='http://user:password@{PUBLIC_IP}/'>내 정보</a>"
                f"<a href='http://{PUBLIC_IP}:8080/skip'>다른 사이트</a></main>"
            ),
        )

    text = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/start")
    assert calls == ["/start", "/guides/list/"]
    assert text.startswith("계정\n가이드\n별 관측\n다시 보기\n")
    assert text.count(f"http://{PUBLIC_IP}/guides/night/") == 1
    assert "미확인" in text
    assert all(
        s not in text for s in ("#a", "/skip", "secret", "private", "password", "alert", "/account")
    )


async def test_reader_limits_unvisited_links_and_keeps_full_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = "원문" * 2300 + " 마지막 문단"
    links = "".join(f"<a href='/guides/{i}'>설명</a>" for i in range(300))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=links + f"<article>{body}</article>")

    text = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/")
    assert body in text
    assert 1 <= text.count(f"http://{PUBLIC_IP}/guides/") <= 24
    assert len(text.split(body)[1]) <= 3100


async def test_reader_drops_closed_dialogs_and_their_links_but_keeps_the_actual_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="""
        <main>
          <div class="modal fade" aria-hidden="true">
            <h4>Permission denied!</h4><p>이용이 거부 되었습니다.</p>
            <a href="/forbidden">비공개</a>
          </div>
          <aside role="alertdialog" aria-hidden="true">정말로 삭제 하시겠습니까?</aside>
          <dialog><p hidden>삭제 취소</p><a href="/do-not-visit">닫기</a></dialog>
          <template><a href="/unused">unused</a></template>
          <div hidden>열 수 없는 자료입니다.</div>
          <span aria-hidden="true">2027년</span>
          <table><tr><td>1월 8일</td></tr></table>
          <dialog open>공개 공지</dialog>
          <a href="/calendar">달력 자료</a>
        </main>""",
        )

    result = await _run_scraper(monkeypatch, handler, f"http://{PUBLIC_IP}/report")
    for text in ("2027년", "1월 8일", "공개 공지", f"http://{PUBLIC_IP}/calendar"):
        assert text in result
    for text in (
        "denied",
        "거부",
        "삭제",
        "없는 자료",
        "비공개",
        "forbidden",
        "unused",
        "do-not-visit",
    ):
        assert text not in result


async def test_public_page_with_a_visible_denial_does_not_lose_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='<main><div class="modal">Permission denied!</div></main>')

    assert "Permission denied!" in await _run_scraper(
        monkeypatch, handler, f"http://{PUBLIC_IP}/page"
    )
