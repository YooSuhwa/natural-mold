"""Catalog entry for the same local clock used by the agent runtime."""

from typing import Any

from app.agent_runtime.temporal import build_temporal_context
from app.tools.domain import ToolDefinition, ToolRunContext


async def _run(context: ToolRunContext) -> dict[str, Any]:
    if context.parameters or context.credentials is not None:
        raise ValueError("현재 시각 도구는 입력이나 자격증명 없이 실행합니다.")
    return build_temporal_context()


definition = ToolDefinition(
    key="builtin:current_datetime",
    display_name="현재 시각",
    description="서울 기준으로 현재 날짜와 시각, 요일, 이번 주말과 다음 주 날짜를 확인합니다.",
    category="general",
    icon_id="calendar",
    runner=_run,
)
