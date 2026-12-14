"""Catalog entry for the guarded public page reader used in chat."""

from app.tools.domain import ToolDefinition, ToolRunContext
from app.tools.parameters import FieldDef, FieldKind


async def _run(context: ToolRunContext) -> str:
    from app.agent_runtime.tool_factory import scrape_web_page

    url = context.parameters.get("url")
    if not isinstance(url, str) or not url.strip() or context.credentials is not None:
        raise ValueError("공개 웹 페이지 주소를 입력하세요. 인증 정보는 사용할 수 없습니다.")
    return await scrape_web_page(context.http_client, url)


definition = ToolDefinition(
    key="builtin:web_scraper",
    display_name="웹 페이지 읽기",
    description="주소를 지정해 공개 웹 페이지의 본문을 읽고 검색 결과의 원문을 확인합니다.",
    category="search",
    icon_id="search",
    parameters=[
        FieldDef(
            name="url", display_name="URL", kind=FieldKind.STRING, required=True, runtime_only=True
        )
    ],
    runner=_run,
)
