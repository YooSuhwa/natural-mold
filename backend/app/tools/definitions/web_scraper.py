"""Catalog entry for the guarded public page reader used in chat."""

from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.parameters import FieldDef, FieldKind


async def _run(context: ToolRunContext) -> str:
    from app.tool_gateway.executors.builtin import scrape_web_page

    url = context.parameters.get("url")
    if not isinstance(url, str) or not url.strip() or context.credentials is not None:
        raise ValueError("공개 웹 페이지 주소를 입력하세요. 인증 정보는 사용할 수 없습니다.")
    return await scrape_web_page(context.http_client, url)


PAGE_READER_DESCRIPTION = (
    "공개 웹 본문을 읽습니다. 사용자, 검색 결과, 원문에서 확인한 주소를 그대로 사용하세요. "
    "주소를 추측하지 마세요. 필요한 글이 없으면 제목으로 다시 검색하세요. "
    "링크 목록은 해당 글을 열어 확인하기 전까지 근거로 쓰지 마세요. "
    "필요한 근거를 확보하면 같은 주제의 조회를 멈추세요."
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
