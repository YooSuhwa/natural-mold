"""Phase 4 — 미들웨어 추천 서브에이전트.

AgentCreationIntent + 도구 목록을 분석하여 미들웨어를 추천한다.
사용 가능한 미들웨어 카탈로그를 동적으로 주입한다 (AD-7).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agent_runtime.builder.sub_agents.helpers import invoke_with_json_retry, load_prompt
from app.schemas.builder import (
    AgentCreationIntent,
    MiddlewareRecommendation,
    ToolRecommendation,
)

logger = logging.getLogger(__name__)

_FALLBACK_PROMPT = (
    "AgentCreationIntent와 도구 목록을 분석하여 적합한 미들웨어를 추천한다. "
    "카탈로그에 있는 미들웨어만 추천하고, JSON 배열로만 응답한다."
)

SYSTEM_PROMPT = load_prompt("middleware_recommender.md") or _FALLBACK_PROMPT


def _format_catalog(middlewares_catalog: list[dict[str, Any]]) -> str:
    if not middlewares_catalog:
        return "(사용 가능한 미들웨어가 없습니다)"
    lines: list[str] = []
    for m in middlewares_catalog:
        mtype = m.get("type", "")
        name = m.get("name", "")
        desc = m.get("description", "")
        category = m.get("category", "")
        provider = m.get("provider_specific")
        suffix = f" [provider: {provider}]" if provider else ""
        lines.append(f"- {mtype} ({name}, {category}): {desc}{suffix}")
    return "\n".join(lines)


def _build_task_description(
    intent: AgentCreationIntent,
    tools: list[ToolRecommendation],
    middlewares_catalog: list[dict[str, Any]],
) -> str:
    tool_names = [t.tool_name for t in tools]
    catalog_text = _format_catalog(middlewares_catalog)
    return (
        "다음 정보를 분석하여 필요한 미들웨어들을 추천해주세요:\n\n"
        f"AgentCreationIntent:\n{intent.model_dump_json(indent=2)}\n\n"
        f"추천된 도구들: {json.dumps(tool_names, ensure_ascii=False)}\n\n"
        f"## 사용 가능한 미들웨어 카탈로그\n{catalog_text}\n\n"
        "위 카탈로그에서 에이전트의 성능, 보안, 안정성을 고려한 "
        "미들웨어들을 추천해주세요.\n"
        "각 미들웨어에 대해 middleware_name, description, reason을 "
        "포함한 JSON 배열로 반환해주세요."
    )


async def recommend_middlewares(
    intent: AgentCreationIntent,
    tools: list[ToolRecommendation],
    middlewares_catalog: list[dict[str, Any]],
) -> list[MiddlewareRecommendation]:
    """Intent + 도구 기반으로 미들웨어를 추천한다."""
    description = _build_task_description(intent, tools, middlewares_catalog)

    # The catalog's spelling for each type, also found by the class name the catalog shows
    # beside it (``ToolRetryMiddleware``): finalization keeps only exact catalog keys, so
    # another spelling shown on the approval card would be dropped from the agent.
    catalog_keys = {m.get("type", "").lower(): m.get("type", "") for m in middlewares_catalog}
    for m in middlewares_catalog:
        if m.get("name"):
            catalog_keys.setdefault(m["name"].lower(), m.get("type", ""))

    try:
        raw_list = await invoke_with_json_retry(
            SYSTEM_PROMPT,
            description,
            retry_suffix=(
                "\n\n[시스템] 이전 응답이 유효한 JSON 배열이 아니었습니다. "
                "반드시 JSON 배열 형식으로만 응답해주세요."
            ),
        )
        if not isinstance(raw_list, list):
            raise ValueError("Expected JSON array")

        recommendations: list[MiddlewareRecommendation] = []
        for item in raw_list:
            name = item.get("middleware_name", "")
            key = catalog_keys.get(name.lower())
            if key is None:
                logger.warning("Filtered out non-existent middleware: %s", name)
            # Once per type: two spellings of one type would store it twice, and a run
            # refuses duplicate middleware.
            elif key not in {r.middleware_name for r in recommendations}:
                recommendations.append(MiddlewareRecommendation(**{**item, "middleware_name": key}))
        return recommendations
    except (ValueError, TypeError) as exc:
        logger.error("Middleware recommendation failed after retries: %s", exc)
        return []
