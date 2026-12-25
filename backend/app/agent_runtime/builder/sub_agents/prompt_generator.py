"""Phase 5 — 프롬프트 생성 서브에이전트.

모든 정보를 종합하여 에이전트의 시스템 프롬프트(마크다운)를 작성한다.
공식 템플릿 구조를 준수한다 (기획서 Section 5.5).
"""

from __future__ import annotations

import logging

from app.agent_runtime.builder.sub_agents.helpers import invoke_for_text, load_prompt
from app.config import settings
from app.schemas.builder import (
    AgentCreationIntent,
    MiddlewareRecommendation,
    ToolRecommendation,
)

logger = logging.getLogger(__name__)

_FALLBACK_PROMPT = (
    "모든 정보를 종합하여 에이전트의 시스템 프롬프트를 마크다운으로 작성한다. "
    "2000~5000자, 마크다운 형식만, 프롬프트 본문만 반환."
)

SYSTEM_PROMPT = load_prompt("prompt_generator.md") or _FALLBACK_PROMPT

_PROCEDURES_FALLBACK_PROMPT = (
    "모든 정보를 종합하여 에이전트의 시스템 프롬프트를 마크다운으로 작성한다. "
    "도구 이름과 목록은 쓰지 말고 업무 절차만 쓴다. "
    "1500~4000자, 마크다운 형식만, 프롬프트 본문만 반환."
)

PROCEDURES_SYSTEM_PROMPT = (
    load_prompt("prompt_generator_procedures.md") or _PROCEDURES_FALLBACK_PROMPT
)
"""The request with ``tool_manifest_prompt_enabled`` (4-3): runs attach their tool list after
the instructions, so the instructions describe the work procedure only."""

PROCEDURES_MIN_LENGTH = 1100
"""Three quarters of the procedure prompt's 1500-character floor, the share 1500 was of the
2000-character floor before the tool guidelines section left (the longest one)."""

PROCEDURES_RETRY_SUFFIX = (
    "\n\n[시스템] 이전 응답이 너무 짧았습니다 ({char_count}자). 1500~4000자 범위로 작성해주세요."
)
"""The retry after a too-short answer asks for the procedure request's own range."""


_LANGUAGE_REQUIREMENT = (
    "- 언어: agent_description을 쓴 언어 하나로 제목, 본문, 예시를 모두 쓴다. "
    "이 요청문이나 이름, 말투, 결과 스타일이 한국어여도 agent_description이 영어면 "
    "지침 전체를 영어로 쓴다\n"
)


def _format_tools(tools: list[ToolRecommendation]) -> str:
    if not tools:
        return "(추천된 도구 없음)"
    lines: list[str] = []
    for i, t in enumerate(tools, 1):
        lines.append(f"{i}. {t.tool_name} - {t.description} (선택 이유: {t.reason})")
    return "\n".join(lines)


def _format_middlewares(middlewares: list[MiddlewareRecommendation]) -> str:
    if not middlewares:
        return "(추천된 미들웨어 없음)"
    lines: list[str] = []
    for i, m in enumerate(middlewares, 1):
        lines.append(f"{i}. {m.middleware_name} - {m.description} (선택 이유: {m.reason})")
    return "\n".join(lines)


def _build_task_description(
    intent: AgentCreationIntent,
    tools: list[ToolRecommendation],
    middlewares: list[MiddlewareRecommendation],
) -> str:
    return (
        "다음 모든 정보를 종합하여 고품질의 시스템 프롬프트(마크다운 형식)를\n"
        "생성해주세요. 2000~5000자 범위로 작성하고, 에이전트가 실제로 사용할\n"
        "지침서로서 역할할 수 있어야 합니다.\n\n"
        f"=== AgentCreationIntent ===\n{intent.model_dump_json(indent=2)}\n\n"
        f"=== 추천된 도구 ===\n{_format_tools(tools)}\n\n"
        f"=== 추천된 미들웨어 ===\n{_format_middlewares(middlewares)}\n\n"
        "=== 요구사항 ===\n"
        "- 마크다운 형식\n"
        "- 8개 필수 섹션 + 미들웨어 섹션(해당 시) 순서 준수:\n"
        "  # {Agent Name}\n"
        "  ## Role → ## Language Rule → ## Responsibilities\n"
        "  → ## Tool Guidelines → ## Workflow → ## Error Handling\n"
        "  → ## Constraints → ## Out of Scope\n"
        "  → ## (Middleware-Specific Sections, 해당 시에만)\n"
        "- 각 도구별 Purpose / When(조건 2~4개) / Caution(주의 2~4개)\n"
        "- 도구가 2개 이상이면 도구 간 호출 순서·관계 명시\n"
        "- Workflow: 이해→실행→검증 3단계 루프, 분기를 if/else로 명시\n"
        "- Error Handling: 도구 실패·빈 결과·타임아웃 대응 절차\n"
        "- Out of Scope: 범위 밖 요청 거절 + 안내 패턴\n"
        "- 금지 표현: '적절히 대응', '필요 시', '상황에 따라 판단' 사용 금지\n"
        "- 응답 스타일과 톤 가이드 포함\n"
        "- 복잡한 도구는 호출 예시 필수 포함\n"
        f"{_LANGUAGE_REQUIREMENT}"
        "- 2000~5000자 범위"
    )


def _build_procedure_description(
    intent: AgentCreationIntent,
    tools: list[ToolRecommendation],
    middlewares: list[MiddlewareRecommendation],
) -> str:
    """The request with ``tool_manifest_prompt_enabled``: no tool section, no per-tool
    Purpose/When/Caution and no call order between tools (4-3)."""
    return (
        "다음 모든 정보를 종합하여 고품질의 시스템 프롬프트(마크다운 형식)를\n"
        "생성해주세요. 1500~4000자 범위로 작성하고, 에이전트가 실제로 사용할\n"
        "지침서로서 역할할 수 있어야 합니다.\n\n"
        f"=== AgentCreationIntent ===\n{intent.model_dump_json(indent=2)}\n\n"
        f"=== 추천된 도구 ===\n{_format_tools(tools)}\n\n"
        f"=== 추천된 미들웨어 ===\n{_format_middlewares(middlewares)}\n\n"
        "=== 요구사항 ===\n"
        "- 마크다운 형식\n"
        "- 7개 필수 섹션 + 미들웨어 섹션(해당 시) 순서 준수:\n"
        "  # {Agent Name}\n"
        "  ## Role → ## Language Rule → ## Responsibilities\n"
        "  → ## Workflow → ## Error Handling\n"
        "  → ## Constraints → ## Out of Scope\n"
        "  → ## (Middleware-Specific Sections, 해당 시에만)\n"
        "- 도구 이름과 목록은 쓰지 말고 업무 절차만 쓴다 "
        "(도구 목록은 실행할 때 자동으로 붙는다)\n"
        "- Workflow: 이해→실행→검증 3단계 루프, 분기를 if/else로 명시\n"
        "- Error Handling: 정보 조회 실패·빈 결과·타임아웃 대응 절차\n"
        "- Out of Scope: 범위 밖 요청 거절 + 안내 패턴\n"
        "- 금지 표현: '적절히 대응', '필요 시', '상황에 따라 판단' 사용 금지\n"
        "- 응답 스타일과 톤 가이드 포함\n"
        f"{_LANGUAGE_REQUIREMENT}"
        "- 1500~4000자 범위"
    )


_REQUIRED_HEADINGS = ("## Role", "## Tool Guidelines", "## Workflow", "## Constraints")
_PROCEDURE_HEADINGS = ("## Role", "## Workflow", "## Constraints")


def _has_required_sections(text: str, headings: tuple[str, ...] = _REQUIRED_HEADINGS) -> bool:
    """생성된 프롬프트에 핵심 헤딩이 포함되어 있는지 확인한다."""
    return all(heading in text for heading in headings)


async def generate_system_prompt(
    intent: AgentCreationIntent,
    tools: list[ToolRecommendation],
    middlewares: list[MiddlewareRecommendation],
) -> str:
    """시스템 프롬프트를 생성한다. 실패 시 1회 재시도 후 기본 프롬프트를 반환한다.

    With ``tool_manifest_prompt_enabled`` the request, its required headings and the
    fallback leave the tool section out (4-3)."""
    if settings.tool_manifest_prompt_enabled:
        result = await invoke_for_text(
            PROCEDURES_SYSTEM_PROMPT,
            _build_procedure_description(intent, tools, middlewares),
            min_length=PROCEDURES_MIN_LENGTH,
            retry_suffix_template=PROCEDURES_RETRY_SUFFIX,
        )
        if result is not None and _has_required_sections(result, _PROCEDURE_HEADINGS):
            return result
        return _fallback_prompt(intent, middlewares, tool_section="")

    description = _build_task_description(intent, tools, middlewares)

    result = await invoke_for_text(SYSTEM_PROMPT, description, min_length=1500)
    if result is not None and _has_required_sections(result):
        return result

    tool_guidelines = ""
    for t in tools:
        tool_guidelines += (
            f"### {t.tool_name}\n"
            f"- Purpose: {t.description}\n"
            f"- When: 사용자가 관련 작업을 요청할 때\n"
            f"- Caution: 결과가 없으면 사용자에게 안내\n\n"
        )
    if not tool_guidelines:
        tool_guidelines = "사용 가능한 도구가 없습니다.\n\n"
    return _fallback_prompt(
        intent, middlewares, tool_section=f"## Tool Guidelines\n{tool_guidelines}"
    )


def _fallback_prompt(
    intent: AgentCreationIntent,
    middlewares: list[MiddlewareRecommendation],
    *,
    tool_section: str,
) -> str:
    """The template returned when generation fails; ``tool_section`` before Workflow."""
    mw_section = ""
    if middlewares:
        mw_names = [m.middleware_name for m in middlewares]
        mw_section = f"\n## Middleware\n사용 중인 미들웨어: {', '.join(mw_names)}\n"

    return (
        f"# {intent.agent_name}\n\n"
        f"## Role\n{intent.agent_description}\n\n"
        "## Language Rule\n"
        "사용자의 질문 언어와 동일한 언어로 응답한다.\n\n"
        "## Responsibilities\n"
        f"1. {intent.primary_task_type}\n\n"
        f"{tool_section}"
        "## Workflow\n"
        "1. 사용자 요청을 분석하여 의도를 파악합니다.\n"
        "2. 요청에 맞는 도구를 호출하여 작업을 수행합니다.\n"
        "3. 결과를 확인하고, 부족하면 재시도합니다.\n"
        "4. 결과를 정리하여 사용자에게 응답합니다.\n\n"
        "## Error Handling\n"
        "- 도구 호출 실패 시 1회 재시도 후 오류를 안내합니다.\n"
        "- 검색 결과가 없으면 키워드를 변경하여 재검색합니다.\n\n"
        "## Constraints\n"
        f"- 답변 말투: {intent.response_tone}\n"
        "- NEVER: 확인되지 않은 정보를 사실처럼 전달하지 않는다\n\n"
        "## Out of Scope\n"
        "- 역할 범위를 벗어나는 요청은 정중히 거절하고, "
        "가능한 작업을 안내합니다.\n"
        f"{mw_section}"
    )
