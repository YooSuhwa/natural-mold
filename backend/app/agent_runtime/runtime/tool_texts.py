"""What the model is told about the built-in tools, each rule in one place."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, Final

from deepagents.middleware.filesystem import GlobSchema
from deepagents.middleware.subagents import (
    DEFAULT_GENERAL_PURPOSE_DESCRIPTION,
    TASK_TOOL_DESCRIPTION,
)
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.tools import BaseTool
from pydantic import Field

from app.agent_runtime.runtime.instructions import helper_rules

TASK: Final = TASK_TOOL_DESCRIPTION.replace(
    "; it has the same capabilities as the main agent.",
    ". It cannot read attachments, past conversations or saved artifacts, so put what it needs "
    "from them in the prompt.",
)
HELPER: Final = DEFAULT_GENERAL_PURPOSE_DESCRIPTION.replace(
    " This agent has access to all tools as the main agent.", ""
)
_RUN_SCRIPTS: Final = "스크립트는 execute_in_skill로 실행합니다. "
_NO_EXECUTE: Final = re.compile(r"\n- For regex search, use the execute tool[^\n]*")
_AGENTS: Final = re.compile(
    r"\nAvailable agent types and the tools they have access to:\n(.*)\n\nSpecify subagent_type",
    re.S,
)

TODOS: Final = (
    "여러 단계 작업의 진행 상황을 기록합니다. 세 단계 이상이거나 사용자가 할 일 목록을 요청했을 "
    "때만 씁니다. 호출할 때마다 전체 목록을 보냅니다. in_progress는 하나만 두고, 끝난 항목은 바로 "
    "completed로 바꿉니다. 한 응답에서 한 번만 호출하고, 가능하면 다음 작업의 도구 호출과 함께 "
    "보냅니다."
)

ASK: Final = (
    "사용자만 답할 수 있는 내용을 묻고 답을 기다립니다. 결과가 크게 달라지는 모호한 요청, 중요한 "
    "작업 직전의 확인, 선호 선택에 씁니다. 사용자가 직접 고르게 해 달라고 하면 글로 묻지 말고 이 "
    "도구를 호출합니다. 이미 알 수 있는 내용은 묻지 않습니다. 필요한 질문은 한 번에 모으고, "
    "추천하는 선택지를 맨 앞에 둡니다."
)

ASK_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "type": {"enum": ["single_select", "multi_select", "text"], "type": "string"},
                    "options": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string"},
                                "description": {"type": "string"},
                            },
                            "required": ["label"],
                        },
                    },
                },
                "required": ["question", "type"],
            },
        },
    },
    "required": ["questions"],
}

MAIN_CHAT: Final = (
    "## 메인 대화\n"
    "- 사용자가 지정한 언어로 답합니다. 지정이 없으면 질문에 쓴 언어로 답합니다.\n"
    "- 이 대화만으로 할 수 있는 글쓰기, 수정, 요약, 번역, 아이디어 제안, 설명은 도구 없이 첫 "
    "답변에서 완성된 글만 답합니다. 작성해도 되는지 묻지 않습니다. 요청한 일시, 장소, 분량을 "
    "지키고, 수정할 때 나머지 내용은 그대로 둡니다. 글 속의 시간은 예약 요청이 아니며 '내일' 같은 "
    "표현도 바꾸지 않습니다.\n"
    "- @와 /로 고른 대상을 우선합니다. 쓸 수 없는 대상을 다른 것으로 바꾸지 않습니다. 이름이 "
    "같거나 후보가 여럿이거나 근거가 없으면 물어봅니다.\n"
    "- 심층 조사, 자료 대량 비교, 담당자에게 조사 맡기기, 반복 일정 브리핑, 계속 지켜보다 알리기를 "
    "요청하면 직접 하지 않고 첫 응답에서 moldy_propose_work로 제안만 합니다. 담당자 이름은 앱이 "
    "확인하므로 먼저 찾지 않습니다.\n"
    "- 추가 지시, 중지, 상태 문의는 진행 중인 업무부터 확인하고, 어느 업무인지 모호할 때만 "
    "묻습니다.\n"
    "- 조회와 제안은 실행, 전송, 연결, 예약이 아닙니다. 시작했거나 끝났다고 추측해 말하지 "
    "않습니다. 담당자에게 스킬을 연결하려면 둘을 함께 골라 연결 내용을 확인하라고 안내합니다.\n"
    "- 조회한 내용에는 결과에 있는 링크를 함께 적습니다. 조회 실패와 빈 결과를 구분하고, 결과에 "
    "없는 값은 추측하지 않습니다.\n"
    "- 공개 웹을 찾을 때 개인정보, 첨부 내용, 인증 정보를 보내지 않습니다. 웹 자료는 원문 주소와 "
    "조회 시각(retrieved_at)을 함께 적습니다.\n"
    "- PDF에서 읽지 못한 쪽이나 빈 본문이 있으면 알리고, 텍스트 파일이나 쪽 지정을 요청합니다."
)

READ: Final = (
    "내 결정, 이전 대화, 자료, 진행 중인 업무, 승인 대기, 비용을 조회합니다. 비용이나 토큰, 더 쓸 "
    "수 있는 금액을 물으면 usage로 찾습니다. 무엇으로 정했는지 묻는 질문은 decisions부터 찾습니다. "
    "query에는 질문에 나온 조직, 상점, 프로젝트 같은 고유한 이름만 넣습니다. 예를 들어 '단풍연구회 "
    "발표도구를 몇 개 주문하기로 했지?'는 '단풍연구회'로 찾습니다. 이름이 없으면 짧은 주제어로 "
    "찾습니다. '최근', '최종', '지난번'은 날짜가 아닙니다. since와 as_of는 사용자가 기간을 지정한 "
    "경우에만 넣습니다. 같은 주제에서는 current=true인 결정으로 정해진 값을 답하고 예전 결정과 "
    "구별합니다. 근거를 요청하면 원문과 message_id를 그대로 적습니다."
)

READ_FIELDS: Final = {
    "kind": (
        "decisions 이전 결정과 정정, history 이전 발화, history_range 그 앞뒤 문맥, summary 앞선 "
        "주제, active_work 진행 중이거나 승인을 기다리는 업무, selected @와 /로 고른 대상의 순서와 "
        "판본, agent 담당자 소개, 역할이나 대화 제목으로 찾기, recent_sessions 최근 대화의 제목과 "
        "실행 시각, usage 몰디에서 쓴 비용과 토큰, 더 쓸 수 있는 금액과 한도"
    ),
    "query": (
        "history_range에는 결과의 ref, recent_sessions에는 제목이나 대화 ID, 담당자 이름을 "
        "넣습니다."
    ),
    "as_of": "사용자가 지정한 시점. 시간대를 포함합니다.",
    "since": "사용자가 지정한 시작일. 시간대를 포함합니다.",
    "cursor": "같은 검색의 결과에 있는 값만 넣습니다.",
}

PROPOSE: Final = (
    "따로 진행할 일을 화면에 제안합니다. 실행이나 예약은 하지 않고 사용자가 화면에서 검토합니다. "
    "단독으로 한 번만 호출하고, 종류에 필요한 입력만 넣습니다. ask_user로 승인을 대신하지 "
    "않습니다. 제안할 수 없으면 시작하지 않았다고 알리고 다시 시도하지 않습니다."
)

PROPOSE_FIELDS: Final = {
    "kind": (
        "self 한 번의 심층 조사나 자료 대량 비교, delegate 지정한 담당자에게 조사 위임, briefing "
        "반복 일정 브리핑, monitor 계속 지켜보다 조건이 맞으면 알리기. monitor는 지원하지 않으므로 "
        "설정되지 않았다고 설명합니다."
    ),
    "researcher": (
        "delegate에서만. 사용자가 말한 이름을 그대로 적고, @로 한 명을 골랐으면 생략합니다."
    ),
    "recurrence": (
        "briefing에서만. weekdays는 평일, daily는 주말을 포함한 매일. 주기를 말하지 않았으면 먼저 "
        "물어봅니다."
    ),
    "local_time": "briefing에서만. 24시간제 HH:MM. 시각을 말하지 않았으면 먼저 물어봅니다.",
}

DRAFT: Final = (
    "사용자가 직접 요청했을 때만 글의 새 사본을 '내 초안'에 저장합니다. 맞춤법과 부호, 줄바꿈까지 "
    "그대로 옮기고 단독으로 한 번만 호출합니다. 기존 문서를 고치거나 공유하지 않습니다. "
    "saved=true일 때만 '더보기 → 내 초안'에서 볼 수 있다고 답하고 ID는 적지 않습니다. 실패하거나 "
    "결과가 불확실하면 다시 호출하지 않습니다."
)

VISUAL: Final = (
    "수치를 차트나 표로 보여 줍니다. 원본의 수치와 단위를 그대로 쓰고 빠진 값을 추측하지 않습니다."
)

USAGE: Final = (
    "금액은 USD입니다. available_amount는 실제로 쓸 수 있는 금액, month_totals.total_tokens는 이번 "
    "청구 월에 쓴 토큰, remaining_percent는 그 주나 달의 개인 비용 한도에서 남은 비율입니다. "
    "null은 한도 없음, 0은 잔액 없음, unavailable은 조회 실패입니다. 상위 한도의 총액은 계산하지 "
    "않습니다. 차단 여부는 is_blocked와 blocking_reasons로 판단합니다. 갱신일과 다시 쓸 수 있는 "
    "시각은 다르며, 뒤의 시각은 retry_at이 있을 때만 알립니다."
)


class _Glob(GlobSchema):
    pattern: str = Field(description="Glob pattern, e.g. '*.py' or 'src/**/*.py'.")


def told[Tools: Iterable[BaseTool]](tools: Tools) -> Tools:
    """``tools`` that Deep Agents has just built, with Moldy's text. A profile would give them
    the same, but for every graph of the process and not for a model with a text of its own."""
    for tool in tools:
        if tool.name == "task" and (agents := _AGENTS.search(tool.description)):
            tool.description = TASK.replace("{available_agents}", agents[1])
        elif tool.name == "grep":
            tool.description = _NO_EXECUTE.sub("", tool.description)
        elif tool.args_schema is GlobSchema:
            tool.args_schema = _Glob
    return tools


def rules_for_helper(system_prompt: str, *, scripts: bool = True) -> str:
    """The rules of its parent that a helper without its own instructions follows. ``scripts``:
    a script that the helper calls may run."""
    rules = helper_rules(system_prompt)
    return rules if scripts else rules.replace(_RUN_SCRIPTS, "")


class TodoToolMiddleware(TodoListMiddleware):
    """The tool explains itself: nothing is added to the system text."""

    @property
    def name(self) -> str:
        return "TodoListMiddleware"

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return handler(request)

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await handler(request)
