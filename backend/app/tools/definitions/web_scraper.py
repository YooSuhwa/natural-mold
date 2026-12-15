"""Catalog entry for the guarded public page reader used in chat."""

from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.parameters import FieldDef, FieldKind


async def _run(context: ToolRunContext) -> str:
    from app.agent_runtime.tool_factory import scrape_web_page

    url = context.parameters.get("url")
    if not isinstance(url, str) or not url.strip() or context.credentials is not None:
        raise ValueError("공개 웹 페이지 주소를 입력하세요. 인증 정보는 사용할 수 없습니다.")
    return await scrape_web_page(context.http_client, url)


PAGE_READER_DESCRIPTION = (
    "공개 웹 본문을 읽습니다. 사용자나 검색 결과가 제공한 정확한 주소를 사용하세요. "
    "검색 결과가 사이트 첫 화면이면 제목으로 다시 검색하고 글의 주소를 추측하지 마세요. "
    "읽지 못한 페이지는 근거에서 제외하세요."
)


definition = ToolDefinition(
    key="builtin:web_scraper",
    display_name="웹 페이지 읽기",
    description=PAGE_READER_DESCRIPTION,
    category="search",
    icon_id="search",
    parameters=[
        FieldDef(
            name="url", display_name="URL", kind=FieldKind.STRING, required=True, runtime_only=True
        )
    ],
    runner=_run,
)
