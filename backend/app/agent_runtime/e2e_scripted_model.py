from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from copy import deepcopy
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult, LLMResult
from langchain_core.tools import BaseTool
from pydantic import PrivateAttr

from app.agent_runtime.e2e_gateway_approval_script import gateway_approval_message
from app.agent_runtime.e2e_langgraph_v3_script import (
    LANGGRAPH_V3_MARKER,
    is_langgraph_v3_prompt,
    is_langgraph_v3_subagent_prompt,
    langgraph_v3_message,
    langgraph_v3_subagent_parts,
    langgraph_v3_subagent_response,
)
from app.agent_runtime.e2e_room_connection_script import (
    ROOM_CONNECTION_HELD_MARKER,
    ROOM_CONNECTION_MARKER,
    room_connection_message,
)
from app.agent_runtime.e2e_room_progress_script import ROOM_PROGRESS_MARKER, ROOM_PROGRESS_PARTS
from app.agent_runtime.e2e_runtime_filesystem_policy_script import (
    runtime_filesystem_policy_message,
)
from app.agent_runtime.e2e_runtime_todo_policy_script import runtime_todo_policy_message
from app.agent_runtime.ui_data_projection import DEMO_UI_DATA_TOOL_NAME, demo_ui_data_tool_name
from app.config import settings
from app.seed.e2e_examples import EXAMPLES

logger = logging.getLogger(__name__)
_invoked_model: ContextVar[E2EScriptedChatModel | None] = ContextVar(
    "invoked_scripted_model", default=None
)

SCRIPTED_DOCUMENT_COMMANDS: dict[str, dict[str, str]] = {
    "E2E_CHECKED_REPORT": {
        "skill_directory": "/skills/verified-document",
        "command": "python scripts/prepare.py --input examples/report.json",
    },
    "E2E_CHECKED_SLIDES": {
        "skill_directory": "/skills/verified-document",
        "command": "python scripts/prepare.py --input examples/slides.json",
    },
    "E2E_CHECKED_SHEET": {
        "skill_directory": "/skills/verified-document",
        "command": "python scripts/prepare.py --input examples/sheet.json",
    },
    "E2E_CHECKED_FORM": {
        "skill_directory": "/skills/verified-document",
        "command": "python scripts/prepare.py --input examples/form.json",
    },
    "E2E_MARKDOWN_FILE": {
        "skill_directory": "/skills/markdown-document",
        "command": "python scripts/generate.py --input examples/notice.json --output notice.md",
    },
    "E2E_DOCX": {
        "skill_directory": "/skills/docx-document",
        "command": (
            "node scripts/create_docx.cjs --input examples/e2e-docx.json "
            "--output moldy-docx-demo.docx"
        ),
    },
    "E2E_XLSX": {
        "skill_directory": "/skills/xlsx-spreadsheet",
        "command": (
            "node scripts/create_xlsx.cjs --input examples/e2e-xlsx.json "
            "--output moldy-xlsx-demo.xlsx"
        ),
    },
    "E2E_PPTX": {
        "skill_directory": "/skills/pptx-presentation",
        "command": (
            "node scripts/create_pptx.cjs --input examples/e2e-pptx.json "
            "--output moldy-pptx-demo.pptx"
        ),
    },
    "E2E_HWPX": {
        "skill_directory": "/skills/patent-hwpx-generator",
        "command": (
            "python scripts/generate_hwpx.py --input examples/e2e-patent.json "
            "--output moldy-patent-demo.hwpx"
        ),
    },
}
LANGGRAPH_V3_ARTIFACT_COMMAND = {
    "skill_directory": "/skills/docx-document",
    "command": "node scripts/create_langgraph_v3_artifacts.cjs --prefix moldy-langgraph-v3",
}

SLOW_STREAM_MARKER = "E2E_SLOW_STREAM"
ROOM_LITERAL_MENTION_MARKER = "E2E_ROOM_LITERAL_MENTION"
ROOM_LITERAL_MENTION_PARTS = (
    "요청을 확인했습니다. ",
    "다음 문장은 ",
    "답변에 인용한 ",
    "예시입니다. ",
    "@검토 ",
    "지금 실행",
)
ERROR_MARKER = "E2E_ERROR"
SLOW_STREAM_PARTS = (
    "E2E slow ",
    "stream ",
    "completed ",
    "after ",
    "detached ",
    "navigation.",
)
VISUAL_SLOW_STREAM_MARKER = "E2E_VISUAL_SLOW_STREAM"
CONVERSATION_GATE_MARKER = "E2E_CONVERSATION_GATE"
CHAT_REFUSAL_MARKER = "E2E_CHAT_SAFETY_REFUSAL"
CONVERSATION_GATE_PARTS = (
    "Gate stream started. " + "This sentence is safe to display. " * 16,
    "Contact: fixture.",
    "output@",
    "example.invalid. ",
    "The last part is safe. " * 16,
    "Gate stream complete.",
)
CONVERSATION_GATE_MARKDOWN_PARTS = (
    "## 요약:\n\n" + "I/O and build_version. 설명을 계속합니다. " * 16,
    "다음 설명입니다. " * 24,
    "\n\nContact: fixture.",
    "output@",
    "example.invalid. ",
    "The last part is safe. " * 16,
    "End of the report.",
)
VISUAL_SLOW_STREAM_PARTS = (
    "E2E visual ",
    "stream ",
    "fixture ",
    "is ",
    "still ",
    "running; ",
    "the ",
    "assistant ",
    "response ",
    "is ",
    "partial, ",
    "the ",
    "thread ",
    "remains ",
    "active, ",
    "and ",
    "the ",
    "capture ",
    "should ",
    "show ",
    "an ",
    "in-progress ",
    "message ",
    "before ",
    "the ",
    "remaining ",
    "chunks ",
    "arrive; ",
    "visual ",
    "stream ",
    "fixture ",
    "complete.",
)
ARTIFACT_SLOW_FINAL_MARKER = "E2E_ARTIFACT_SLOW_FINAL"
ARTIFACT_SLOW_FINAL_PARTS = (
    "E2E artifact ",
    "final response ",
    "is still ",
    "streaming ",
    "while the ",
    "generated ",
    "file is ",
    "already ",
    "visible, ",
    "then ",
    "completed ",
    "after generated file.",
)
TOKEN_USAGE_MARKER = "E2E_TOKEN_USAGE_STREAM"  # noqa: S105 — E2E marker, not a secret
TOKEN_USAGE_CONTENT = "E2E token usage isolated conversation response."  # noqa: S105 — E2E fixture text, not a secret
TOKEN_USAGE_METADATA: UsageMetadata = {
    "input_tokens": 30,
    "output_tokens": 12,
    "total_tokens": 42,
}
CHAT_RICH_OUTPUT_MARKER = "E2E_CHAT_RICH_OUTPUTS"
CHAT_RICH_OUTPUT_PROMPT = (
    "체크리스트, 표, TypeScript 코드, 수식, 이미지, 링크, 인용문, "
    "Mermaid 다이어그램을 모두 포함해서 채팅 출력 예시를 보여줘"
)
CHAT_RICH_OUTPUT_CONTENT = "\n".join(
    (
        "# E2E rich output contract",
        "",
        "이 응답은 채팅 렌더러가 여러 출력 형식을 안정적으로 유지하는지 확인합니다.",
        "",
        "- [x] E2E checklist item",
        "- Inline code: `e2e_inline_code`",
        "",
        "| Surface | Contract |",
        "| --- | --- |",
        "| Table | E2E table cell |",
        "",
        "```ts",
        "export function e2eRichOutput(value: number): number {",
        "  return value + 7",
        "}",
        "```",
        "",
        "Inline math $x + y = z$ and block math:",
        "",
        "$$",
        "a^2 + b^2 = c^2",
        "$$",
        "",
        "![E2E rich output image](/moldy-login/idle.webp)",
        "",
        "[E2E reference link](https://example.com/e2e-chat-rich-output)",
        "",
        "> E2E blockquote remains rendered.",
        "",
        "```mermaid",
        "flowchart LR",
        "  A[E2E Mermaid Source] --> B[E2E Mermaid Rendered]",
        "```",
    )
)
DAILY_GREETING_MARKER = "E2E_DAILY_GREETING"
DAILY_GREETING_CONTENT = "\n".join(
    (
        "안녕하세요! 일상을 도와드리는 비서예요. 😊",
        "",
        "오늘은 이런 걸 함께 할 수 있어요:",
        "",
        "- 📅 일정 정리와 리마인더",
        "- 🍳 식단·운동 루틴 추천",
        "- 🔎 궁금한 정보 검색 요약",
        "",
        "무엇부터 시작해볼까요?",
    )
)
HITL_APPROVAL_MARKER = "E2E_HITL_APPROVAL"
HITL_MULTI_MARKER = "E2E_HITL_MULTI"
HITL_MULTI_TOOL_CALLS = (
    {
        "id": "call_e2e_hitl_multi_0",
        "name": "execute_in_skill",
        "args": {
            "skill_directory": "/skills/docx-document",
            "command": (
                "node scripts/create_docx.cjs --input examples/e2e-docx.json "
                "--output moldy-hitl-multi-1.docx"
            ),
        },
    },
    {
        "id": "call_e2e_hitl_multi_1",
        "name": "execute_in_skill",
        "args": {
            "skill_directory": "/skills/docx-document",
            "command": (
                "node scripts/create_docx.cjs --input examples/e2e-docx.json "
                "--output moldy-hitl-multi-2.docx"
            ),
        },
    },
)
HITL_REJECTED_ACK_CONTENT = (
    "알겠습니다. 요청하신 도구 실행은 취소했어요. 다른 도움이 필요하면 말씀해 주세요."
)
HITL_EDIT_MARKER = "E2E_HITL_EDIT"
HITL_EDIT_TOOL_CALL = {
    "id": "call_e2e_hitl_edit",
    "name": "edit_file",
    "args": {
        "file_path": "/conversations/deploy-config.yaml",
        "old_string": "region: us-east-1",
        "new_string": "region: ap-northeast-2",
        "api_key": "sk-live-9d8f7a6b5c4e3210fedcba98",
    },
}
SKILL_BUILDER_WRITE_MARKER = "E2E_SKILL_BUILDER_WRITE"
SKILL_BUILDER_VALIDATE_MARKER = "E2E_SKILL_BUILDER_VALIDATE"
SKILL_BUILDER_TEST_MARKER = "E2E_SKILL_BUILDER_TEST"
SKILL_BUILDER_RETEST_MARKER = "E2E_SKILL_BUILDER_RETEST"
SKILL_BUILDER_FINALIZE_MARKER = "E2E_SKILL_BUILDER_FINALIZE"
SKILL_BUILDER_FINALIZE_CONFLICT_MARKER = "E2E_SKILL_BUILDER_FINALIZE_CONFLICT"
_SKILL_DRAFT_PATH_RE = re.compile(r"/skill-drafts/[0-9a-fA-F-]{36}")
SKILL_BUILDER_SANDBOX_OUTPUT = "E2E_DRAFT_SANDBOX_OK"
SKILL_BUILDER_SKILL_MD = (
    "---\n"
    "name: e2e-notes\n"
    'description: "Use when summarizing meeting notes into action items for the E2E tour."\n'
    "---\n\n"
    "Use when summarizing meeting notes. Run scripts/hello.py to verify the sandbox.\n"
)
SKILL_BUILDER_SCRIPT = f"print('{SKILL_BUILDER_SANDBOX_OUTPUT}')\n"
SKILL_BUILDER_TEST_COMMAND = "python scripts/hello.py"
SKILL_BUILDER_RETEST_COMMAND = "python scripts/hello.py --again"
SKILL_BUILDER_WRITE_FINAL = "드래프트 파일을 작성했습니다. SKILL.md와 스크립트를 확인해 주세요."
SKILL_BUILDER_VALIDATE_FINAL = "드래프트 검증을 실행했습니다. 오른쪽 레일에서 결과를 확인하세요."
SKILL_BUILDER_TEST_FINAL = "드래프트 시험 실행이 끝났습니다."
SKILL_BUILDER_FINALIZE_FINAL = "스킬을 저장했습니다. 스킬 목록에서 확인할 수 있어요."
SKILL_BUILDER_FINALIZE_CONFLICT_FINAL = (
    "원본 스킬이 세션 시작 후 변경되어 저장하지 못했습니다. "
    "최신 버전에서 개선 세션을 다시 시작해 주세요."
)


SKILL_EVAL_WITH_ARM_PROMPT_HEAD = "You are Moldy's skill evaluation with-skill arm."
SKILL_EVAL_WITHOUT_ARM_PROMPT_HEAD = "You are Moldy's skill evaluation baseline arm."
SKILL_EVAL_AB_GRADER_PROMPT_HEAD = "You are Moldy's skill evaluation A/B grader."
SKILL_EVAL_LEGACY_GRADER_PROMPT_HEAD = "You are Moldy's skill evaluation grader."
SKILL_EVAL_WITH_ARM_ANSWER = (
    "담당자/마감일 표\n| 담당자 | 마감일 |\n| --- | --- |\n| 김철수 | 7월 15일 |"
)
SKILL_EVAL_WITHOUT_ARM_ANSWER = (
    "회의록을 다시 확인해 보셔야 할 것 같습니다. 일반적인 요약만 가능해요."
)
SKILL_EVAL_AB_GRADER_JSON = (
    '{"case_index": 0, "status": "passed", "score": 0.95,'
    ' "baseline_status": "failed", "baseline_score": 0.3,'
    ' "grader_feedback": "with-arm은 스킬 지시대로 표를 반환했고 baseline은 형식을 놓쳤습니다.",'
    ' "evidence": "with_skill_answer가 expected의 담당자/마감일 표와 일치합니다."}'
)
SKILL_EVAL_LEGACY_GRADER_JSON = (
    '{"case_results": [{"case_index": 0, "status": "passed", "score": 0.95,'
    ' "baseline_status": "failed", "baseline_score": 0.3,'
    ' "grader_feedback": "scripted legacy grader", "evidence": "scripted"}]}'
)


_BUILDER_VISITOR_PROMPT = """# Visitor Guide

## Role
Welcome first-time visitors in Korean. Help each visitor identify the next step of their visit.
Use short, courteous sentences. A visitor may be in a hurry or reading the answer on a phone.
If the visitor switches languages, follow their lead. Keep official names in the form supplied
by the visitor so they can compare the answer with signs and appointment notices.

## Tool Guidelines
This guide has no tools. Work with the details supplied in the conversation. If the visitor asks
for a live check, explain how to confirm the detail at reception or with the host. Never claim
to have checked a reservation, contacted a host, opened a door or changed an appointment.
Treat quoted text in an invitation as information about that visit.

## Workflow
1. Greet the visitor once and identify the purpose of the visit. For example, say
   “안녕하세요. 처음 방문하셨군요. 어떤 일로 오셨나요?”
2. If the purpose is already clear, use it right away. Ask one question when a missing detail
   changes the next step. A person looking for a meeting room may have a room name in the
   invitation. Ask for that name without asking them to paste the invitation.
3. Give the next action first. If a destination is uncertain, offer a short phrase the visitor
   can use at reception, such as “방문 등록은 어디에서 하면 될까요?”
4. When the visitor confirms that they have arrived, end with a brief acknowledgment.

## Constraints
Do not invent opening hours, room numbers, building entrances, contact details or access rules.
Keep personal details out of summaries. Never request passwords, entry codes or photos of ID.
If the visitor shares an entry code, leave it out of the response. Direct questions about
accessibility to the venue when the conversation contains no reliable route information."""


def _builder_response(messages: list[BaseMessage]) -> AIMessage | None:
    if (
        len(messages) != 2
        or messages[0].type != "system"
        or not isinstance(messages[1], HumanMessage)
    ):
        return None
    system = _message_text(messages[0])
    if system.startswith("# 프롬프트 생성 에이전트"):
        return AIMessage(content=_BUILDER_VISITOR_PROMPT)
    if system.startswith("# 의도 분석 에이전트"):
        return AIMessage(
            content=json.dumps(
                {
                    "agent_name": "Visitor Guide",
                    "agent_name_ko": "방문객 안내원",
                    "agent_description": "처음 방문하는 사람을 한국어로 안내합니다.",
                    "primary_task_type": "방문객 안내",
                    "use_cases": ["처음 방문한 사람에게 인사하기"],
                },
                ensure_ascii=False,
            )
        )
    if system.startswith("당신은 AI 에이전트 네이밍 전문가입니다"):
        return AIMessage(content='["방문객 안내원", "방문 안내 도우미", "방문객 길잡이"]')
    if system.startswith(("# 도구·스킬 추천 에이전트", "# 미들웨어 추천 에이전트")):
        return AIMessage(content="[]")
    return None


def _skill_eval_arm_response(messages: list[BaseMessage]) -> AIMessage | None:
    if not messages:
        return None
    first = messages[0]
    if isinstance(first, HumanMessage | ToolMessage):
        return None
    system_text = _message_text(first)
    if system_text.startswith(SKILL_EVAL_WITH_ARM_PROMPT_HEAD):
        content, tokens_in, tokens_out = SKILL_EVAL_WITH_ARM_ANSWER, 620, 180
    elif system_text.startswith(SKILL_EVAL_WITHOUT_ARM_PROMPT_HEAD):
        content, tokens_in, tokens_out = SKILL_EVAL_WITHOUT_ARM_ANSWER, 240, 60
    elif system_text.startswith(SKILL_EVAL_AB_GRADER_PROMPT_HEAD):
        content, tokens_in, tokens_out = SKILL_EVAL_AB_GRADER_JSON, 900, 120
    elif system_text.startswith(SKILL_EVAL_LEGACY_GRADER_PROMPT_HEAD):
        content, tokens_in, tokens_out = SKILL_EVAL_LEGACY_GRADER_JSON, 900, 120
    else:
        return None
    return AIMessage(
        content=content,
        usage_metadata={
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        },
    )


def _skill_builder_write_tool_calls(workspace: str) -> list[dict[str, Any]]:
    skill = SKILL_BUILDER_SKILL_MD
    script = SKILL_BUILDER_SCRIPT
    if settings.e2e_capture_tour:
        skill = (
            "---\nname: meeting-notes\n"
            "description: 회의록에서 담당자와 할 일, 마감일을 정리합니다.\n"
            "---\n\n회의 내용을 표로 정리하세요.\n"
        )
        script = "print('담당자 | 할 일 | 마감일')\n"
    return [
        {
            "id": "call_e2e_sb_write_skill_md",
            "name": "write_file",
            "args": {"file_path": f"{workspace}/SKILL.md", "content": skill},
        },
        {
            "id": "call_e2e_sb_write_script",
            "name": "write_file",
            "args": {
                "file_path": f"{workspace}/scripts/hello.py",
                "content": script,
            },
        },
    ]


def _skill_builder_tool_calls(human_text: str) -> list[dict[str, Any]] | None:
    """마커 → 이번 턴에 방출할 tool_calls (아니면 None)."""

    if SKILL_BUILDER_WRITE_MARKER in human_text:
        match = _SKILL_DRAFT_PATH_RE.search(human_text)
        if match is None:
            return None
        return _skill_builder_write_tool_calls(match.group(0))
    if SKILL_BUILDER_RETEST_MARKER in human_text:
        return [
            {
                "id": "call_e2e_sb_retest",
                "name": "test_skill_draft",
                "args": {"command": SKILL_BUILDER_RETEST_COMMAND},
            }
        ]
    if SKILL_BUILDER_TEST_MARKER in human_text:
        return [
            {
                "id": "call_e2e_sb_test",
                "name": "test_skill_draft",
                "args": {"command": SKILL_BUILDER_TEST_COMMAND},
            }
        ]
    if SKILL_BUILDER_VALIDATE_MARKER in human_text:
        return [{"id": "call_e2e_sb_validate", "name": "validate_skill", "args": {}}]
    if SKILL_BUILDER_FINALIZE_CONFLICT_MARKER in human_text:
        return [{"id": "call_e2e_sb_finalize_conflict", "name": "finalize_skill", "args": {}}]
    if SKILL_BUILDER_FINALIZE_MARKER in human_text:
        return [{"id": "call_e2e_sb_finalize", "name": "finalize_skill", "args": {}}]
    return None


def _skill_builder_final_content(human_text: str, result: str) -> str | None:
    if SKILL_BUILDER_WRITE_MARKER in human_text:
        return SKILL_BUILDER_WRITE_FINAL
    if SKILL_BUILDER_VALIDATE_MARKER in human_text:
        return SKILL_BUILDER_VALIDATE_FINAL
    if SKILL_BUILDER_RETEST_MARKER in human_text or SKILL_BUILDER_TEST_MARKER in human_text:
        if "test_approval_required" in result:
            return "검사 전에는 초안을 시험 실행할 수 없습니다."
        return SKILL_BUILDER_TEST_FINAL
    if SKILL_BUILDER_FINALIZE_CONFLICT_MARKER in human_text:
        if "SOURCE_SKILL_CHANGED" not in result:
            return "원본 변경 충돌을 확인하지 못했습니다."
        return SKILL_BUILDER_FINALIZE_CONFLICT_FINAL
    if SKILL_BUILDER_FINALIZE_MARKER in human_text:
        if '"intake_id"' in result:
            return "저장 전 스킬 검사를 요청했습니다."
        return SKILL_BUILDER_FINALIZE_FINAL
    return None


ROOM_CLOCK_APPROVAL_MARKER = "E2E_ROOM_CLOCK_APPROVAL"
ROOM_MULTIPLE_CHOICES_MARKER = "E2E_ROOM_MULTIPLE_CHOICES"
ROOM_CLOCK_APPROVAL_FINAL = "E2E room clock approval complete."
ROOM_CLOCK_HELD_MARKER = "rooms_s15_held_clock_note"
ROOM_CLOCK_HELD_FINAL = "E2E room clock continued with the held note."
TOOL_GROUP_MARKER = "E2E_TOOL_GROUP"
TOOL_GROUP_GROUPED_TOOL = "current_datetime"
TOOL_GROUP_GROUPED_COUNT = 3
TOOL_GROUP_SEPARATE_TOOL = "resolve_relative_date"
TOOL_GROUP_FINAL_CONTENT = "E2E tool group rendering complete."


def _tool_group_tool_calls() -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = [
        {
            "id": f"call_e2e_tool_group_dt_{index}",
            "name": TOOL_GROUP_GROUPED_TOOL,
            "args": {},
        }
        for index in range(TOOL_GROUP_GROUPED_COUNT)
    ]
    calls.append(
        {
            "id": "call_e2e_tool_group_relative",
            "name": TOOL_GROUP_SEPARATE_TOOL,
            "args": {"expression": "오늘"},
        }
    )
    return calls


SEARCH_GROUP_MARKER = "E2E_SEARCH_GROUP"
SEARCH_GROUP_TOOL = "tavily_search"
SEARCH_GROUP_QUERIES = ("react routing", "react hooks", "typescript generics")
SEARCH_GROUP_COUNT = len(SEARCH_GROUP_QUERIES)
SEARCH_GROUP_SOURCE_COUNT = 9
SEARCH_GROUP_DOMAIN_COUNT = 5
SEARCH_GROUP_FINAL_CONTENT = "E2E search group rendering complete."


def _search_group_tool_calls() -> list[dict[str, Any]]:
    return [
        {
            "id": f"call_e2e_search_group_{index}",
            "name": SEARCH_GROUP_TOOL,
            "args": {"query": query},
        }
        for index, query in enumerate(SEARCH_GROUP_QUERIES)
    ]


MEMORY_SAVE_MARKER = "E2E_MEMORY_SAVE"
MEMORY_SAVE_CONTENT = "사용자는 결론 먼저, 표 중심의 보고서를 선호한다."
MEMORY_SAVE_REASON = "사용자가 보고서 형식을 명시적으로 지정함"
MEMORY_PROPOSE_MARKER = "E2E_MEMORY_PROPOSE"
MEMORY_PROPOSE_CONTENT = "매주 월요일 아침에 주간 계획 브리핑을 받고 싶어한다."
MEMORY_PROPOSE_REASON = "반복 일정 선호로 보임 — 저장 여부는 사용자 확인 필요"
MEMORY_FINAL_CONTENT = "E2E memory tool run complete."


SEARCH_RICH_MARKER = "E2E_SEARCH_RICH"
SEARCH_RICH_QUERY = "에이전트 실행 환경 오버뷰"
SEARCH_RICH_FINAL_CONTENT = "E2E rich search rendering complete."
SEARCH_SHOP_MARKER = "E2E_SEARCH_SHOP"
SEARCH_SHOP_QUERY = "shop:무선 키보드"
SEARCH_SHOP_FINAL_CONTENT = "E2E shop search rendering complete."


def _single_search_tool_call(marker: str, query: str) -> list[dict[str, Any]]:
    return [
        {
            "id": f"call_{marker.lower()}",
            "name": SEARCH_GROUP_TOOL,
            "args": {"query": query},
        }
    ]


UI_DATA_DEMO_MARKER = "E2E_UI_DATA_DEMO"
UI_DATA_TOOL_NAME = DEMO_UI_DATA_TOOL_NAME
UI_DATA_TOOL_CALL_ID = "call_e2e_ui_data_demo"
UI_DATA_DEMO_FINAL_CONTENT = "E2E generative UI demo rendered."
UI_DATA_KIND_BY_MARKER = {
    "E2E_UI_DATA_DEMO": "demo_note",
    "E2E_UI_DATA_TABLE": "data_table",
    "E2E_UI_DATA_CHART": "chart",
    "E2E_UI_DATA_STATS": "stats",
    "E2E_UI_DATA_TERMINAL": "terminal",
}
UI_DATA_DEMO_TOOL_NAME = UI_DATA_TOOL_NAME
UI_DATA_DEMO_TOOL_CALL_ID = UI_DATA_TOOL_CALL_ID


def _ui_data_marker_kind(human_text: str) -> str | None:
    for marker, kind in UI_DATA_KIND_BY_MARKER.items():
        if marker in human_text:
            return kind
    return None


ASK_USER_FRUIT_MARKER = "E2E_ASK_USER_FRUIT"
ASK_USER_FRUIT_TOOL_CALL_ID = "call_e2e_ask_user_fruit"
ASK_USER_FRUIT_PREFACE_CONTENT = "네, 골라봐요!"
ASK_USER_FRUIT_FINAL_CONTENT = "E2E ask_user fruit selection received."
ASK_USER_FRUIT_TOOL_ARGS = {
    "mode": "option_list",
    "title": "입력이 필요합니다",
    "question": "어떤 과일이 좋아요?",
    "options": [
        {"id": "apple", "label": "🍎 꿀사과"},
        {"id": "grape", "label": "🍇 포도"},
        {"id": "pear", "label": "🍐 배"},
    ],
    "minSelections": 1,
    "maxSelections": 1,
}

ASK_USER_VARIANTS: dict[str, dict[str, Any]] = {
    "E2E_ASK_USER_ROOM_OPTION": {
        "preface": "Choose a summary format.",
        "args": {
            "question": "Which private Room summary format should be used?",
            "options": ["Private Room outline", "Private Room annotation"],
        },
        "final": "E2E room choice received.",
    },
    "E2E_ASK_USER_TEXT": {
        "preface": "어떤 톤으로 작성할까요?",
        "args": {"question": "원하시는 글의 톤을 자유롭게 적어주세요. (예: 친근하게, 전문적으로)"},
        "final": "E2E ask_user text input received.",
    },
    "E2E_ASK_USER_MULTI": {
        "preface": "관심 있는 운동을 모두 골라주세요!",
        "args": {
            "mode": "option_list",
            "title": "입력이 필요합니다",
            "question": "관심 있는 운동을 모두 선택하세요 (복수 선택 가능)",
            "options": [
                {"id": "run", "label": "🏃 러닝"},
                {"id": "swim", "label": "🏊 수영"},
                {"id": "yoga", "label": "🧘 요가"},
                {"id": "climb", "label": "🧗 클라이밍"},
            ],
            "minSelections": 1,
            "maxSelections": 3,
        },
        "final": "E2E ask_user multi-select received.",
    },
    "E2E_ASK_USER_FLOW": {
        "preface": "여행 취향을 몇 가지 여쭤볼게요.",
        "args": {
            "mode": "question_flow",
            "title": "여행 선호 조사",
            "questions": [
                {
                    "id": "dest",
                    "label": "목적지",
                    "question": "어디로 떠나고 싶으세요?",
                    "type": "single_select",
                    "options": ["국내", "아시아", "유럽"],
                    "required": True,
                },
                {
                    "id": "act",
                    "label": "활동",
                    "question": "하고 싶은 활동을 모두 고르세요",
                    "type": "multi_select",
                    "options": ["맛집 투어", "휴양", "액티비티", "쇼핑"],
                },
                {
                    "id": "note",
                    "label": "메모",
                    "question": "추가로 원하는 점이 있다면 적어주세요",
                    "type": "text",
                },
            ],
        },
        "final": "E2E ask_user question flow received.",
    },
}


def _ask_user_variant(human_text: str) -> tuple[str, dict[str, Any]] | None:
    for marker, variant in ASK_USER_VARIANTS.items():
        if marker in human_text:
            return marker, variant
    return None


def _is_rich_output_request(human_text: str) -> bool:
    if CHAT_RICH_OUTPUT_MARKER in human_text:
        return True

    lowered = human_text.lower()
    requested_surfaces = ("체크리스트", "표", "코드", "수식", "이미지", "링크")
    mentions_required_surfaces = all(surface in human_text for surface in requested_surfaces)
    mentions_quote = "인용" in human_text or "blockquote" in lowered
    mentions_mermaid = "mermaid" in lowered or "머메이드" in human_text
    return mentions_required_surfaces and mentions_quote and mentions_mermaid


def _is_ask_user_fruit_request(human_text: str) -> bool:
    if ASK_USER_FRUIT_MARKER in human_text:
        return True

    lowered = human_text.lower()
    asks_user = "ask user" in lowered or "ask_user" in lowered
    mentions_fruit_options = all(option in human_text for option in ("사과", "포도", "배"))
    return asks_user and mentions_fruit_options


def _report_language(prompt: str) -> str | None:
    if not _is_hitl_approval_request(prompt):
        return None
    if re.search(r"주간\s*보고서", prompt):
        return "ko"
    if re.search(r"\bweekly\s+(?:product\s+)?report\b", prompt, re.IGNORECASE):
        return "en"
    return None


def _report_args(language: str, output: str = "weekly-report.docx") -> dict[str, str]:
    filename = EXAMPLES[language]["reportInput"]
    return {
        "skill_directory": "/skills/docx-document",
        "command": f"node scripts/create_docx.cjs --input examples/{filename} --output {output}",
    }


def _is_hitl_approval_request(human_text: str) -> bool:
    if HITL_APPROVAL_MARKER in human_text:
        return True

    lowered = human_text.lower()
    mentions_tool = "mcp" in lowered or "도구" in human_text or "tool" in lowered
    mentions_hitl = "hitl" in lowered or "승인" in human_text or "approval" in lowered
    mentions_execution = (
        "사용" in human_text or "실행" in human_text or "use" in lowered or "run" in lowered
    )
    return mentions_tool and mentions_hitl and mentions_execution


def _is_hitl_multi_request(human_text: str) -> bool:
    return HITL_MULTI_MARKER in human_text


def _is_hitl_edit_request(human_text: str) -> bool:
    return HITL_EDIT_MARKER in human_text


def _document_tool_call(marker: str, tool_args: dict[str, str]) -> dict[str, Any]:
    return {
        "id": f"call_{marker.lower()}",
        "name": "execute_in_skill",
        "args": dict(tool_args),
    }


def _is_rejected_tool_message(message: ToolMessage) -> bool:
    """A HITL rejection (not a tool execution error).

    ``HumanInTheLoopMiddleware`` returns a rejected tool call as an error
    ``ToolMessage`` whose content says the tool was rejected / not executed. A
    tool that ran and failed is also an error ToolMessage, so match on the
    rejection wording rather than status alone.
    """
    if getattr(message, "status", None) != "error":
        return False
    content = _message_text(message).lower()
    return "rejected the tool call" in content or "was not executed" in content


def plain_tool_results(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """The messages as the tools answered: scripts match on and repeat the bare result."""
    from app.agent_runtime.runtime.tool_result_boundary import marks

    plain: list[BaseMessage] = []
    for message in messages:
        if isinstance(message, ToolMessage):
            opening, closing = marks(message.tool_call_id)
            content = message.content
            if isinstance(content, str):
                content = content.removeprefix(f"{opening}\n").removesuffix(f"\n{closing}")
            elif content and content[0] == {"type": "text", "text": opening}:
                content = content[1:-1]
            message = message.model_copy(update={"content": content})
        plain.append(message)
    return plain


def _message_text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return str(content)


def _room_fixture_script(messages: list[BaseMessage]) -> str | None:
    """Select an existing synthetic response from the fixture agent's own instructions.

    Room admission freezes the human input. Its test agent can still request a
    known scripted response, just as a live provider would follow that agent's
    instructions. Inspect only system messages and leave the transcript untouched.
    """
    for message in messages:
        if message.type == "system":
            match = re.search(
                r"<rooms-acceptance-script>(E2E_[A-Z0-9_]{1,80})</rooms-acceptance-script>",
                _message_text(message),
            )
            if match:
                script = match[1].partition("_ROOMS_")[0]
                if script in {
                    ASK_USER_FRUIT_MARKER,
                    DAILY_GREETING_MARKER,
                    HITL_EDIT_MARKER,
                    ROOM_CLOCK_APPROVAL_MARKER,
                    ROOM_MULTIPLE_CHOICES_MARKER,
                    ROOM_CONNECTION_MARKER,
                    ROOM_LITERAL_MENTION_MARKER,
                    TOKEN_USAGE_MARKER,
                    TOOL_GROUP_MARKER,
                }:
                    return script
    return None


def _matches_clock_call(prior: BaseMessage | None, result: ToolMessage) -> bool:
    calls = prior.tool_calls if isinstance(prior, AIMessage) else []
    return len(calls) == 1 and (calls[0]["name"], calls[0]["args"], calls[0].get("id")) == (
        "current_datetime",
        {},
        result.tool_call_id,
    )


def _room_clock_held_message(messages: list[BaseMessage], room_script: str | None) -> AIMessage:
    if (
        len(messages) >= 4
        and isinstance(messages[-1], HumanMessage)
        and messages[-1].content == ROOM_CLOCK_HELD_MARKER
        and isinstance(result := messages[-2], ToolMessage)
        and result.status == "success"
        and result.name == "current_datetime"
        and _matches_clock_call(messages[-3], result)
        and sum(
            isinstance(m, HumanMessage) and _message_text(m) == ROOM_CLOCK_HELD_MARKER
            for m in messages
        )
        == 1
    ):
        source = next((m for m in reversed(messages[:-3]) if isinstance(m, HumanMessage)), None)
        if source is not None and (
            room_script == ROOM_CLOCK_APPROVAL_MARKER
            or ROOM_CLOCK_APPROVAL_MARKER in _message_text(source)
        ):
            return AIMessage(content=ROOM_CLOCK_HELD_FINAL)
    return AIMessage(content="E2E room clock held note unavailable.")


def _room_clock_message(messages: list[BaseMessage], tools: Sequence[str]) -> AIMessage:
    turn = sum(isinstance(message, HumanMessage) for message in messages)
    last = messages[-1]
    if isinstance(last, ToolMessage):
        prior = next(
            (m for m in reversed(messages[:-1]) if isinstance(m, (AIMessage, HumanMessage))), None
        )
        if _matches_clock_call(prior, last):
            if _is_rejected_tool_message(last):
                return AIMessage(content=HITL_REJECTED_ACK_CONTENT)
            if last.status == "success":
                return AIMessage(content=ROOM_CLOCK_APPROVAL_FINAL)
        return AIMessage(content="E2E room clock result unavailable.")
    if "current_datetime" not in tools:
        return AIMessage(content="E2E room clock tool unavailable.")
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"call_e2e_room_clock_turn_{turn}", "name": "current_datetime", "args": {}}
        ],
    )


WORKFLOW_OUTPUT_TOOL = "WorkflowOutput"
WORKFLOW_YES_MARKER = "E2E_WORKFLOW_YES"


def _scripted_value(schema: dict[str, Any], yes: bool) -> Any:
    options = [item for item in schema.get("anyOf", []) if item.get("type") != "null"]
    if options:
        return _scripted_value(options[0], yes)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "boolean":
        return yes
    if kind in ("integer", "number"):
        return 1
    if kind == "array":
        item = schema.get("items") or {}
        return [_scripted_value(item, yes), _scripted_value(item, yes)]
    if kind == "object":
        return {}
    return "E2E 응답"


def workflow_output_args(properties: dict[str, Any], human_text: str) -> dict[str, Any]:
    yes = WORKFLOW_YES_MARKER in human_text
    return {name: _scripted_value(spec, yes) for name, spec in properties.items()}


WORKFLOW_EDIT_TOOL = "WorkflowEdit"
WORKFLOW_CALL_MARKER = "E2E_CALL_WORKFLOW"
WORKFLOW_ASK_MARKER = "E2E_WORKFLOW_ASK"


def workflow_edit_args(payload_text: str) -> dict[str, Any]:
    try:
        payload = json.loads(payload_text)
    except (json.JSONDecodeError, TypeError):
        payload = {}
    request = str(payload.get("request", ""))
    agents = payload.get("agents") or []
    nodes = (payload.get("draft") or {}).get("nodes") or []
    if WORKFLOW_ASK_MARKER in request or not agents or len(nodes) > 1:
        return {"kind": "question", "message": "어떤 자료를 다루는 흐름인가요?"}
    agent_id = agents[0]["id"]
    return {
        "kind": "edit",
        "message": "주제를 받아 조사하고 요약을 결과로 내보냅니다.",
        "plan": ["주제 입력 추가", "조사 단계 추가", "결과 출력 추가"],
        "commands": [
            {
                "op": "set_inputs",
                "inputs": [{"name": "topic", "type": "string", "label": "주제"}],
            },
            {
                "op": "add_node",
                "node": {
                    "id": "research",
                    "type": "agent",
                    "label": "자료 조사",
                    "agent_id": agent_id,
                    "prompt": [
                        {"text": "주제: "},
                        {"ref": {"node": "input", "path": "/topic"}},
                    ],
                    "output_schema": {
                        "type": "object",
                        "properties": {"summary": {"type": "string"}},
                        "required": ["summary"],
                    },
                },
            },
            {
                "op": "add_node",
                "node": {
                    "id": "done",
                    "type": "output",
                    "label": "요약 출력",
                    "fields": {"summary": [{"ref": {"node": "research", "path": "/summary"}}]},
                },
            },
            {"op": "connect", "from": "start", "to": "research"},
            {"op": "connect", "from": "research", "to": "done"},
        ],
    }


def _slow_stream_parts() -> tuple[str, ...]:
    if settings.e2e_capture_tour:
        return ("회의 안건을 ", "먼저 정리하고 ", "참석자에게 ", "자료를 공유하세요.")
    return SLOW_STREAM_PARTS


def _visual_stream_parts() -> tuple[str, ...]:
    if settings.e2e_capture_tour:
        return tuple("다음 분기에는 사용자 의견을 분류하고 우선순위를 정해 개선안을 검토합니다.")
    return VISUAL_SLOW_STREAM_PARTS


def _conversation_gate_parts(prompt: str) -> tuple[str, ...]:
    if "E2E_CONVERSATION_GATE_MARKDOWN" in prompt:
        return CONVERSATION_GATE_MARKDOWN_PARTS
    return CONVERSATION_GATE_PARTS


_TOUR_REPLIES = {
    **dict.fromkeys(UI_DATA_KIND_BY_MARKER, "요청하신 자료를 정리했어요."),
    **dict.fromkeys(ASK_USER_VARIANTS, "선택하신 내용을 반영할게요."),
    ASK_USER_FRUIT_MARKER: "선택한 과일로 간식을 준비할게요.",
    TOOL_GROUP_MARKER: "오늘 날짜와 시각을 확인했어요.",
    SEARCH_GROUP_MARKER: "주제별로 참고할 자료를 모았어요.",
    SEARCH_RICH_MARKER: "에이전트 실행 환경에 관한 주요 자료를 정리했어요.",
    SEARCH_SHOP_MARKER: "무선 키보드 가격을 비교했어요.",
    MEMORY_SAVE_MARKER: "기억할 내용을 정리했어요.",
    MEMORY_PROPOSE_MARKER: "기억할 내용을 정리했어요.",
}
_TOUR_MARKERS = {prompt: f"E2E_{key}" for key, prompt in EXAMPLES["ko"]["tour"].items()}


def _tour_request(prompt: str, messages: list[BaseMessage]) -> str:
    """Resolve capture-only instructions without putting control tokens in chat history."""
    marker = _TOUR_MARKERS.get(prompt.strip())
    if not marker:
        return prompt
    if marker.startswith(LANGGRAPH_V3_MARKER) or marker == SKILL_BUILDER_WRITE_MARKER:
        system = "\n".join(_message_text(m) for m in messages if m.type == "system")
        if marker == SKILL_BUILDER_WRITE_MARKER:
            draft = _SKILL_DRAFT_PATH_RE.search(system)
            if not draft:
                raise ValueError("Missing skill draft workspace")
            return f"{marker} {draft.group()}"
        child = re.search(r"자료 조사는 (agent_[0-9a-f]{8})", system)
        if not child:
            raise ValueError("Missing report researcher")
        options = {
            "E2E_LANGGRAPH_V3_CODE": "code_artifact=true",
            "E2E_LANGGRAPH_V3_SLOW": "slow_subagent=true",
        }
        return f"{LANGGRAPH_V3_MARKER} subagent={child[1]} {options.get(marker, '')}"
    return marker


class E2EScriptedChatModel(BaseChatModel):
    """Deterministic dev-only model for document artifact E2E tests."""

    model: str = "document-artifact-scripted"
    slow_stream_delay_seconds: float = 0.75
    _bound_tool_names: tuple[str, ...] = PrivateAttr(default_factory=tuple)
    bound_tool_tokens: int = 0
    _workflow_output_args: dict[str, Any] | None = PrivateAttr(default=None)
    _workflow_chat_tool: tuple[str, str] | None = PrivateAttr(default=None)

    @property
    def _llm_type(self) -> str:
        return "e2e_scripted"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> E2EScriptedChatModel:
        clone = self.model_copy(deep=True)
        names: list[str] = []
        for tool in tools:
            if isinstance(tool, BaseTool):
                names.append(tool.name)
                if tool.name == WORKFLOW_OUTPUT_TOOL:
                    clone._workflow_output_args = dict(tool.args)  # noqa: SLF001
                if tool.name.startswith("workflow_") and clone._workflow_chat_tool is None:  # noqa: SLF001
                    schema = tool.tool_call_schema
                    fields = list(getattr(schema, "model_fields", {}) or {})
                    if fields:
                        clone._workflow_chat_tool = (tool.name, fields[0])  # noqa: SLF001
            elif isinstance(tool, dict):
                if isinstance(tool.get("name"), str):
                    names.append(tool["name"])
                    continue
                function = tool.get("function")
                if isinstance(function, dict) and isinstance(function.get("name"), str):
                    names.append(function["name"])
            elif hasattr(tool, "__name__"):
                names.append(str(tool.__name__))
            elif hasattr(tool, "name") and isinstance(tool.name, str):
                names.append(tool.name)
        clone._bound_tool_names = tuple(names)  # noqa: SLF001 — clone is our own class
        if "tool_search" in names:
            from langchain_core.messages.utils import count_tokens_approximately
            from langchain_core.utils.function_calling import convert_to_openai_tool

            clone.bound_tool_tokens = count_tokens_approximately(
                [], tools=[convert_to_openai_tool(tool) for tool in tools]
            )
        return clone

    def _library_search(self, messages: list[BaseMessage]) -> AIMessage:
        target = "lookup_library_book"
        last = messages[-1]
        if not isinstance(last, ToolMessage):
            from langchain_core.messages import SystemMessage
            from langchain_core.messages.utils import count_tokens_approximately

            from app.agent_runtime.tool_manifest_text import HEADING, SERVICES

            tokens = self.bound_tool_tokens
            for message in messages:
                for heading in (HEADING, SERVICES):
                    if not isinstance(message, SystemMessage) or heading not in message.text:
                        continue
                    block = heading + message.text.split(heading, 1)[1].split("\n\n", 1)[0]
                    if target in block:
                        return AIMessage("검색할 도구가 첫 요청의 지침에 표시됐습니다.")
                    tokens += count_tokens_approximately([SystemMessage(block)])
            if (
                target in self._bound_tool_names
                or "library_catalog_001" not in self._bound_tool_names
                or "call_tool" not in self._bound_tool_names
                or not 0 < tokens <= 10_000
            ):
                return AIMessage("첫 요청의 도구 목록을 확인해 주세요.")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "tool_search",
                        "args": {"query": "library book availability"},
                        "id": f"library-search-{tokens}",
                    }
                ],
            )
        if last.name == "tool_search" and target in _message_text(last):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "call_tool",
                        "args": {"name": target, "arguments": {}},
                        "id": "library-dispatch",
                    }
                ],
            )
        if (
            last.name in {"call_tool", target}
            and last.tool_call_id == "library-dispatch"
            and "BOOK-731" in _message_text(last)
        ):
            first = next(
                (
                    msg
                    for msg in messages
                    if isinstance(msg, ToolMessage) and msg.name == "tool_search"
                ),
                None,
            )
            if first and first.tool_call_id.startswith("library-search-"):
                first_tokens = first.tool_call_id.removeprefix("library-search-")
                return AIMessage(
                    "대출 가능한 도서 번호는 BOOK-731입니다. "
                    f"첫 도구 목록은 {first_tokens}토큰입니다."
                )
        return AIMessage("도서 검색 결과를 확인할 수 없습니다.")

    async def agenerate(
        self, messages: list[list[BaseMessage]], *args: Any, **kwargs: Any
    ) -> LLMResult:
        """Keep the invoked tool bindings when the ID check calls the pre-binding model."""
        token = _invoked_model.set(self)
        try:
            return await super().agenerate(messages, *args, **kwargs)
        finally:
            _invoked_model.reset(token)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from app.chat_recovery.fence import current_run_fence

        model = _invoked_model.get() or self
        result = model._script(plain_tool_results(messages), stop, run_manager, **kwargs)  # noqa: SLF001
        fence = current_run_fence()
        if fence:
            for generation in result.generations:
                for call in getattr(generation.message, "tool_calls", ()):
                    directory = call["args"].get("skill_directory", "")
                    if call["name"] == "execute_in_skill" and directory.startswith("/skills/"):
                        call["args"] = {
                            **call["args"],
                            "skill_directory": f"/runtime/{fence.conversation_id}{directory}",
                        }
        return result

    def _script(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        if any(
            isinstance(message, HumanMessage) and CHAT_REFUSAL_MARKER in _message_text(message)
            for message in messages
        ):
            logger.info("E2E chat safety refusal")
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="", response_metadata={"finish_reason": "content_filter"}
                        )
                    )
                ]
            )
        builder_response = _builder_response(messages)
        if builder_response is not None:
            return ChatResult(generations=[ChatGeneration(message=builder_response)])
        skill_eval_response = _skill_eval_arm_response(messages)
        if skill_eval_response is not None:
            return ChatResult(generations=[ChatGeneration(message=skill_eval_response)])
        human_text = self._latest_human_text(messages)
        if settings.app_env == "dev" and settings.e2e_scripted_model_enabled:
            write = re.fullmatch(r"E2E_GATEWAY_WRITE (gateway_write_[0-9a-f]{8})", human_text)
            if write and write[1] in self._bound_tool_names:
                if isinstance(messages[-1], ToolMessage):
                    reply = AIMessage(content="E2E scripted tool result received.")
                else:
                    reply = AIMessage(
                        content="",
                        tool_calls=[
                            {"name": write[1], "id": f"call_{uuid.uuid4().hex}", "args": {}}
                        ],
                    )
                return ChatResult(generations=[ChatGeneration(message=reply)])
        gateway_review = gateway_approval_message(messages, human_text, self._bound_tool_names)
        if gateway_review is not None:
            return ChatResult(generations=[ChatGeneration(message=gateway_review)])
        if "E2E_ROOM_HANDOFF_STABLE" in human_text or "Unchanged reference." in human_text:
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="Unchanged reference."))]
            )
        sample = re.search(r"E2E_ROOM_HANDOFF_SAMPLE ([1-9])", human_text)
        if sample:
            answer = f"Evidence item {sample.group(1)}."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])
        if "Evidence item " in human_text:
            numbers = sorted(set(re.findall(r"Evidence item ([1-9])\.", human_text)))
            step = re.search(r"Review pass (\d+)", human_text)
            stage = int(step.group(1)) + 1 if step else 1
            answer = " ".join(f"Evidence item {n}." for n in numbers) + f" Review pass {stage}."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])
        peer = re.search(
            r"E2E_ROOM_PEER_DELEGATE ([0-9a-f-]{36})(?: (ALPHA|BETA|UNAVAILABLE|LIMIT))?"
            r"(?: VIA ([0-9a-f-]{36}))?",
            human_text,
        )
        if peer:
            question = "E2E_ROOM_PEER_COUNT" + (f" {peer.group(2)}" if peer.group(2) else "")
            if peer.group(3):
                question = f"E2E_ROOM_PEER_DELEGATE {peer.group(3)} LIMIT"
            if isinstance(messages[-1], ToolMessage) and messages[-1].name == "ask_room_agent":
                reply = AIMessage(content="Peer answer received: " + str(messages[-1].content))
            else:
                reply = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "ask_room_agent",
                            "id": "call_room_peer",
                            "args": {"target_id": peer.group(1), "question": question},
                        }
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=reply)])
        if "E2E_ROOM_PEER_COUNT LIMIT" in human_text:
            state = "present" if "ask_room_agent" in self._bound_tool_names else "absent"
            reply = AIMessage(content=f"Further peer tool {state}.")
            return ChatResult(generations=[ChatGeneration(message=reply)])
        if "E2E_ROOM_PEER_COUNT UNAVAILABLE" in human_text:
            raise RuntimeError("Scripted peer unavailable")
        if "E2E_ROOM_PEER_COUNT" in human_text:
            marker = re.search(r"E2E_ROOM_PEER_COUNT (ALPHA|BETA)", human_text)
            answer = f"Reviewed {marker.group(1)}." if marker else "Seven reviewed records."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

        room_script = _room_fixture_script(messages)
        if (
            human_text in {ROOM_CONNECTION_MARKER, ROOM_CONNECTION_HELD_MARKER}
            or room_script == ROOM_CONNECTION_MARKER
        ):
            message = room_connection_message(
                messages,
                self._bound_tool_names,
                agent_selected=room_script == ROOM_CONNECTION_MARKER,
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if human_text == ROOM_CLOCK_HELD_MARKER:
            return ChatResult(
                generations=[
                    ChatGeneration(message=_room_clock_held_message(messages, room_script))
                ]
            )
        if ROOM_CLOCK_APPROVAL_MARKER in human_text or room_script == ROOM_CLOCK_APPROVAL_MARKER:
            message = _room_clock_message(messages, self._bound_tool_names)
            return ChatResult(generations=[ChatGeneration(message=message)])
        if (
            ROOM_MULTIPLE_CHOICES_MARKER in human_text
            or room_script == ROOM_MULTIPLE_CHOICES_MARKER
        ):
            last = messages[-1]
            if isinstance(last, ToolMessage) and last.name == "ask_user":
                message = AIMessage(content=f"Saved response: {_message_text(last)}")
            else:
                message = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "e2e-room-multiple-choices",
                            "name": "ask_user",
                            "args": {
                                "question": "Which sections should the report include?",
                                "options": ["Summary", "Evidence", "Next steps"],
                                "mode": "multi_select",
                                "min_selections": 2,
                                "max_selections": 2,
                            },
                        }
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if ROOM_LITERAL_MENTION_MARKER in human_text or room_script == ROOM_LITERAL_MENTION_MARKER:
            message = AIMessage(
                content="".join(ROOM_LITERAL_MENTION_PARTS),
                usage_metadata=TOKEN_USAGE_METADATA.copy(),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        assistant_edit_marker = "E2E_ASSISTANT_EDIT:"
        if (
            "update_system_prompt" in self._bound_tool_names
            and human_text.startswith(assistant_edit_marker)
            and not isinstance(messages[-1], ToolMessage)
        ):
            edit = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "update_system_prompt",
                        "args": {
                            "new_system_prompt": human_text[len(assistant_edit_marker) :].strip()
                        },
                        "id": f"e2e-assistant-edit-{uuid.uuid4().hex[:8]}",
                    }
                ],
                usage_metadata={"input_tokens": 13, "output_tokens": 5, "total_tokens": 18},
            )
            return ChatResult(generations=[ChatGeneration(message=edit)])
        if "도서관의 대출 가능 도서를 검색해서 알려줘" in human_text:
            message = self._library_search(messages)
            return ChatResult(generations=[ChatGeneration(message=message)])
        if self._workflow_chat_tool is not None and WORKFLOW_CALL_MARKER in human_text:
            name, argument = self._workflow_chat_tool
            last = messages[-1] if messages else None
            if isinstance(last, ToolMessage) and last.name == name:
                answer = AIMessage(content=f"워크플로 결과를 받았어요: {_message_text(last)[:300]}")
                return ChatResult(generations=[ChatGeneration(message=answer)])
            call = {
                "name": name,
                "args": {argument: human_text},
                "id": f"e2e-wf-{uuid.uuid4().hex[:8]}",
            }
            message = AIMessage(content="", tool_calls=[call])
            return ChatResult(generations=[ChatGeneration(message=message)])
        if WORKFLOW_EDIT_TOOL in self._bound_tool_names:
            args = workflow_edit_args(human_text)
            call = {"name": WORKFLOW_EDIT_TOOL, "args": args, "id": "e2e-workflow-edit"}
            message = AIMessage(
                content="",
                tool_calls=[call],
                usage_metadata={"input_tokens": 17, "output_tokens": 5, "total_tokens": 22},
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if self._workflow_output_args is not None and not isinstance(messages[-1], ToolMessage):
            args = workflow_output_args(self._workflow_output_args, human_text)
            call = {"name": WORKFLOW_OUTPUT_TOOL, "args": args, "id": "e2e-workflow-output"}
            message = AIMessage(content="", tool_calls=[call])
            return ChatResult(generations=[ChatGeneration(message=message)])
        if ERROR_MARKER in human_text:
            raise RuntimeError(
                "RateLimitError: 잠시 후 다시 시도해 주세요."
                if settings.e2e_capture_tour
                else "RateLimitError: E2E scripted model error simulation"
            )
        if is_langgraph_v3_subagent_prompt(human_text):
            return ChatResult(
                generations=[ChatGeneration(message=langgraph_v3_subagent_response(human_text))]
            )

        if is_langgraph_v3_prompt(human_text):
            message = langgraph_v3_message(
                messages,
                human_text,
                bound_tool_names=self._bound_tool_names,
                docx_tool_args=_report_args("ko")
                if settings.e2e_capture_tour
                else LANGGRAPH_V3_ARTIFACT_COMMAND,
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        runtime_filesystem_message = runtime_filesystem_policy_message(messages, human_text)
        if runtime_filesystem_message is not None:
            return ChatResult(generations=[ChatGeneration(message=runtime_filesystem_message)])

        runtime_todo_message = runtime_todo_policy_message(
            messages,
            human_text,
            bound_tool_names=self._bound_tool_names,
        )
        if runtime_todo_message is not None:
            return ChatResult(generations=[ChatGeneration(message=runtime_todo_message)])

        if messages and isinstance(messages[-1], ToolMessage):
            if "E2E_PRIVATE_LOOKUP" in human_text:
                matched = "directory_match" in messages[-1].text
                message = AIMessage(content="Directory record found." if matched else "No match.")
                return ChatResult(generations=[ChatGeneration(message=message)])
            if _is_rejected_tool_message(messages[-1]):
                content = HITL_REJECTED_ACK_CONTENT
                if settings.e2e_fixture_locale == "en":
                    content = (
                        "I won't run the tool. Let me know if you'd like to try something else."
                    )
                message = AIMessage(content=content)
                return ChatResult(generations=[ChatGeneration(message=message)])
            skill_builder_final = _skill_builder_final_content(human_text, messages[-1].text)
            if skill_builder_final is not None:
                message = AIMessage(content=skill_builder_final)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if settings.e2e_capture_tour and human_text in _TOUR_REPLIES:
                message = AIMessage(content=_TOUR_REPLIES[human_text])
                return ChatResult(generations=[ChatGeneration(message=message)])
            if _ui_data_marker_kind(human_text) is not None:
                message = AIMessage(content=UI_DATA_DEMO_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if SEARCH_GROUP_MARKER in human_text:
                message = AIMessage(content=SEARCH_GROUP_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if SEARCH_RICH_MARKER in human_text:
                message = AIMessage(content=SEARCH_RICH_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if SEARCH_SHOP_MARKER in human_text:
                message = AIMessage(content=SEARCH_SHOP_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if MEMORY_SAVE_MARKER in human_text or MEMORY_PROPOSE_MARKER in human_text:
                message = AIMessage(content=MEMORY_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if TOOL_GROUP_MARKER in human_text or room_script == TOOL_GROUP_MARKER:
                message = AIMessage(content=TOOL_GROUP_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            if _is_ask_user_fruit_request(human_text) or room_script == ASK_USER_FRUIT_MARKER:
                message = AIMessage(content=ASK_USER_FRUIT_FINAL_CONTENT)
                return ChatResult(generations=[ChatGeneration(message=message)])
            variant_done = _ask_user_variant(human_text)
            if variant_done is not None:
                message = AIMessage(content=variant_done[1]["final"])
                return ChatResult(generations=[ChatGeneration(message=message)])
            if ARTIFACT_SLOW_FINAL_MARKER in human_text:
                message = AIMessage(content="".join(ARTIFACT_SLOW_FINAL_PARTS))
                return ChatResult(generations=[ChatGeneration(message=message)])
            language = _report_language(human_text)
            if settings.e2e_capture_tour and human_text == HITL_MULTI_MARKER:
                language = "ko"
            if language:
                key = "reportReady" if messages[-1].status == "success" else "reportError"
                content = EXAMPLES[language][key]
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])
            message = AIMessage(
                content="문서 파일 생성이 완료되었습니다. 오른쪽 파일 패널에서 확인하세요."
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if "E2E_GATE_MEMORY_CONTEXT" in human_text:
            note_present = any(
                message.type == "system"
                and "Use concise sentences. Contact [이메일]." in _message_text(message)
                for message in messages
            )
            message = AIMessage(
                content="Operating note available." if note_present else "Operating note missing.",
                usage_metadata=TOKEN_USAGE_METADATA.copy(),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if SLOW_STREAM_MARKER in human_text:
            message = AIMessage(content="".join(_slow_stream_parts()))
            return ChatResult(generations=[ChatGeneration(message=message)])
        if ROOM_PROGRESS_MARKER in human_text:
            message = AIMessage(
                content="".join(ROOM_PROGRESS_PARTS), usage_metadata=TOKEN_USAGE_METADATA.copy()
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if VISUAL_SLOW_STREAM_MARKER in human_text:
            message = AIMessage(
                content="".join(_visual_stream_parts()),
                usage_metadata=TOKEN_USAGE_METADATA.copy(),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if CONVERSATION_GATE_MARKER in human_text:
            logger.info("E2E conversation gate model invocation")
            parts = _conversation_gate_parts(human_text)
            message = AIMessage(
                content="".join(parts),
                usage_metadata=TOKEN_USAGE_METADATA.copy(),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if "E2E_MEMBER_CONTEXT_USAGE" in human_text:
            message = AIMessage(
                content="컨텍스트 사용량 확인을 마쳤습니다.",
                usage_metadata={"input_tokens": 96_000, "output_tokens": 8, "total_tokens": 96_008},
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if TOKEN_USAGE_MARKER in human_text or room_script == TOKEN_USAGE_MARKER:
            message = AIMessage(
                content="이번 주에는 제품 회의와 고객 인터뷰가 예정되어 있어요."
                if settings.e2e_capture_tour
                else TOKEN_USAGE_CONTENT,
                usage_metadata=TOKEN_USAGE_METADATA.copy(),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if _is_rich_output_request(human_text):
            content = CHAT_RICH_OUTPUT_CONTENT
            if settings.e2e_capture_tour:
                content = EXAMPLES["ko"]["workout"]
            message = AIMessage(content=content)
            return ChatResult(generations=[ChatGeneration(message=message)])
        if _is_ask_user_fruit_request(human_text) or room_script == ASK_USER_FRUIT_MARKER:
            message = AIMessage(
                content=ASK_USER_FRUIT_PREFACE_CONTENT,
                tool_calls=[
                    {
                        "id": ASK_USER_FRUIT_TOOL_CALL_ID,
                        "name": "ask_user",
                        "args": dict(ASK_USER_FRUIT_TOOL_ARGS),
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        variant = _ask_user_variant(human_text)
        if variant is not None:
            marker, spec = variant
            message = AIMessage(
                content=spec["preface"],
                tool_calls=[
                    {
                        "id": f"call_{marker.lower()}",
                        "name": "ask_user",
                        "args": deepcopy(spec["args"]),
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        skill_builder_calls = _skill_builder_tool_calls(human_text)
        if skill_builder_calls is not None:
            message = AIMessage(content="", tool_calls=skill_builder_calls)
            return ChatResult(generations=[ChatGeneration(message=message)])

        if _is_hitl_multi_request(human_text):
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        **call,
                        "args": _report_args("ko", output)
                        if settings.e2e_capture_tour
                        else dict(call["args"]),
                    }
                    for call, output in zip(
                        HITL_MULTI_TOOL_CALLS,
                        ("weekly-report.docx", "weekly-report-archive.docx"),
                        strict=True,
                    )
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if _is_hitl_edit_request(human_text) or room_script == HITL_EDIT_MARKER:
            message = AIMessage(
                content="",
                tool_calls=[{**HITL_EDIT_TOOL_CALL, "args": dict(HITL_EDIT_TOOL_CALL["args"])}],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        ui_data_kind = _ui_data_marker_kind(human_text)
        if ui_data_kind is not None:
            args: dict[str, Any] = {} if ui_data_kind == "demo_note" else {"kind": ui_data_kind}
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"call_e2e_ui_data_{ui_data_kind}",
                        "name": demo_ui_data_tool_name(),
                        "args": args,
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if "E2E_PRIVATE_LOOKUP" in human_text:
            from app.conversation_gate.tool_tickets import MARKER

            marker = MARKER.search(human_text)
            message = AIMessage(
                content="",
                tool_calls=_single_search_tool_call(
                    "directory", marker[0] if marker else "missing"
                ),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])
        if SEARCH_GROUP_MARKER in human_text:
            message = AIMessage(content="", tool_calls=_search_group_tool_calls())
            return ChatResult(generations=[ChatGeneration(message=message)])

        if SEARCH_RICH_MARKER in human_text:
            message = AIMessage(
                content="",
                tool_calls=_single_search_tool_call(SEARCH_RICH_MARKER, SEARCH_RICH_QUERY),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if MEMORY_SAVE_MARKER in human_text:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_e2e_memory_save",
                        "name": "save_user_memory",
                        "args": {
                            "content": MEMORY_SAVE_CONTENT,
                            "reason": MEMORY_SAVE_REASON,
                        },
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if MEMORY_PROPOSE_MARKER in human_text:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_e2e_memory_propose",
                        "name": "propose_memory",
                        "args": {
                            "scope": "user",
                            "content": MEMORY_PROPOSE_CONTENT,
                            "reason": MEMORY_PROPOSE_REASON,
                        },
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if SEARCH_SHOP_MARKER in human_text:
            message = AIMessage(
                content="",
                tool_calls=_single_search_tool_call(SEARCH_SHOP_MARKER, SEARCH_SHOP_QUERY),
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if TOOL_GROUP_MARKER in human_text or room_script == TOOL_GROUP_MARKER:
            message = AIMessage(content="", tool_calls=_tool_group_tool_calls())
            return ChatResult(generations=[ChatGeneration(message=message)])

        if _is_hitl_approval_request(human_text):
            tool_call = (
                _document_tool_call("weekly_report", _report_args(language))
                if (language := _report_language(human_text))
                else _document_tool_call("E2E_DOCX", SCRIPTED_DOCUMENT_COMMANDS["E2E_DOCX"])
            )
            message = AIMessage(content="", tool_calls=[tool_call])
            return ChatResult(generations=[ChatGeneration(message=message)])

        if request := re.search(
            r"E2E_WORKING_(PDF|SHEET|HANGUL|LEGACY|FORMWORD|REPORT|PRINTFORM|HWPWORD|MDHANGUL)",
            human_text,
        ):
            output = {
                "PDF": "md",
                "SHEET": "csv",
                "HANGUL": "hwp",
                "LEGACY": "hwpx",
                "FORMWORD": "docx",
                "REPORT": "hwpx",
                "PRINTFORM": "pdf",
                "HWPWORD": "docx",
                "MDHANGUL": "hwpx",
            }[request[1]]
            version = {"LEGACY": 1, "HWPWORD": 1, "MDHANGUL": 3}.get(request[1], 2)
            alias = re.search(r"\[(doc\d+)[^\]]*Working document v" + str(version), human_text)
            if not alias:
                return ChatResult(
                    generations=[ChatGeneration(message=AIMessage(content="Missing source"))]
                )
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "propose_document_conversion",
                                    "id": "call_" + output + "_export",
                                    "args": {"alias": alias.group(1), "target_format": output},
                                }
                            ],
                        )
                    )
                ]
            )

        if "E2E_WORKING_DOC_CONVERT" in human_text:
            alias = re.search(r"\[(doc\d+)[^\]]*Working document v3", human_text)
            if not alias or "행사 안내" not in human_text:
                return ChatResult(
                    generations=[ChatGeneration(message=AIMessage(content="Missing source"))]
                )
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "propose_word_conversion",
                        "id": "call_document_convert",
                        "args": {"alias": alias.group(1)},
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        if "E2E_REVISED_QUESTION" in human_text:
            answer = "Missing revised version"
            if (
                re.search(r"\[doc\d+[^\]]*Working document v2", human_text)
                and "quarterly-review.md" in human_text
                and "Review date revised" in human_text
            ):
                answer = "저장된 첫 줄은 Review date revised입니다."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

        if "E2E_CONVERTED_QUESTION" in human_text:
            answer = "Missing converted version"
            if (
                re.search(r"\[(doc\d+)[^\]]*Working document v1", human_text)
                and "quarterly-review.md" in human_text
                and "Review date" in human_text
            ):
                answer = "변환본의 첫 줄은 Review date입니다."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

        if "E2E_WORKING_DOC_EDIT" in human_text:
            alias = re.search(r"\[(doc\d+)[^\]]*Working document v2", human_text)
            if not alias or "김하늘 · 12월 21일" not in human_text:
                return ChatResult(
                    generations=[
                        ChatGeneration(message=AIMessage(content="Missing working version"))
                    ]
                )
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "propose_document_edit",
                        "id": "call_document_edit",
                        "args": {
                            "alias": alias.group(1),
                            "changes": [{"before": "원본 보존 확인", "value": "행사 안내"}],
                        },
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        for marker, tool_args in SCRIPTED_DOCUMENT_COMMANDS.items():
            if marker in human_text:
                message = AIMessage(
                    content="",
                    tool_calls=[_document_tool_call(marker, tool_args)],
                )
                return ChatResult(generations=[ChatGeneration(message=message)])

        if DAILY_GREETING_MARKER in human_text or room_script == DAILY_GREETING_MARKER:
            message = AIMessage(
                content=DAILY_GREETING_CONTENT,
                usage_metadata={"input_tokens": 18, "output_tokens": 7, "total_tokens": 25},
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

        content = "E2E scripted document model is ready."
        if settings.e2e_capture_tour:
            content = {
                "제품 회의 내용을 요약해줘": "다음 주에 새 안내 화면을 검토하기로 했어요.",
                "제품 회의 안건도 정리해줘": "안내 문구와 출시 일정을 검토할 예정이에요.",
                "다음 제품 회의 일정을 알려줘": "다음 제품 회의는 월요일 오전 10시입니다.",
            }.get(human_text, "요청하신 내용을 확인했어요.")
        for example in EXAMPLES.values():
            meeting = example["meetingPrompt"]
            mention = "@" + example["agent"]
            if human_text.strip().rstrip(".!?") in {
                meeting.rstrip(".!?"),
                f"{mention} {meeting}".rstrip(".!?"),
                f"{meeting} {mention}",
            }:
                items = [f"{i}. {item}" for i, item in enumerate(example["agendaItems"], 1)]
                content = example["agenda"] + "\n\n" + "\n".join(items)
                break
        message = AIMessage(content=content)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ):
        human_text = self._latest_human_text(messages)
        if ROOM_LITERAL_MENTION_MARKER in human_text or (
            _room_fixture_script(messages) == ROOM_LITERAL_MENTION_MARKER
        ):
            for index, part in enumerate(ROOM_LITERAL_MENTION_PARTS):
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds)
                usage = (
                    TOKEN_USAGE_METADATA.copy()
                    if index == len(ROOM_LITERAL_MENTION_PARTS) - 1
                    else None
                )
                yield ChatGenerationChunk(
                    message=AIMessageChunk(content=part, usage_metadata=usage)
                )
            return
        if ERROR_MARKER in human_text:
            raise RuntimeError(
                "RateLimitError: 잠시 후 다시 시도해 주세요."
                if settings.e2e_capture_tour
                else "RateLimitError: E2E scripted model error simulation"
            )
        if is_langgraph_v3_subagent_prompt(human_text):
            for part in langgraph_v3_subagent_parts(human_text):
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds)
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            return

        if (
            messages
            and isinstance(messages[-1], ToolMessage)
            and ARTIFACT_SLOW_FINAL_MARKER in human_text
        ):
            for part in ARTIFACT_SLOW_FINAL_PARTS:
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds)
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            return
        if SLOW_STREAM_MARKER in human_text:
            for part in _slow_stream_parts():
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds)
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            return
        if VISUAL_SLOW_STREAM_MARKER in human_text or ROOM_PROGRESS_MARKER in human_text:
            parts = (
                ROOM_PROGRESS_PARTS
                if ROOM_PROGRESS_MARKER in human_text
                else _visual_stream_parts()
            )
            for part in parts:
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds)
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            yield ChatGenerationChunk(
                message=AIMessageChunk(content="", usage_metadata=TOKEN_USAGE_METADATA.copy())
            )
            return

        if CONVERSATION_GATE_MARKER in human_text:
            logger.info("E2E conversation gate model invocation")
            for i, part in enumerate(_conversation_gate_parts(human_text)):
                if self.slow_stream_delay_seconds > 0:
                    time.sleep(self.slow_stream_delay_seconds * (6 if i == 1 else 1))
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            yield ChatGenerationChunk(
                message=AIMessageChunk(content="", usage_metadata=TOKEN_USAGE_METADATA.copy())
            )
            return

        result = self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        message = result.generations[0].message
        usage_metadata = getattr(message, "usage_metadata", None)
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content=message.content,
                response_metadata=message.response_metadata,
                tool_calls=list(getattr(message, "tool_calls", []) or []),
                usage_metadata=usage_metadata,
            )
        )

    def _latest_human_text(self, messages: list[BaseMessage]) -> str:
        latest_human = next(
            (message for message in reversed(messages) if isinstance(message, HumanMessage)),
            None,
        )
        prompt = _message_text(latest_human) if latest_human is not None else ""
        return _tour_request(prompt, messages) if settings.e2e_capture_tour else prompt


__all__ = [
    "SKILL_BUILDER_FINALIZE_MARKER",
    "SKILL_BUILDER_RETEST_MARKER",
    "SKILL_BUILDER_SANDBOX_OUTPUT",
    "SKILL_BUILDER_TEST_MARKER",
    "SKILL_BUILDER_VALIDATE_MARKER",
    "SKILL_BUILDER_WRITE_MARKER",
    "E2EScriptedChatModel",
    "ARTIFACT_SLOW_FINAL_MARKER",
    "CHAT_RICH_OUTPUT_CONTENT",
    "CHAT_RICH_OUTPUT_MARKER",
    "CHAT_RICH_OUTPUT_PROMPT",
    "DAILY_GREETING_CONTENT",
    "DAILY_GREETING_MARKER",
    "HITL_APPROVAL_MARKER",
    "HITL_EDIT_MARKER",
    "HITL_EDIT_TOOL_CALL",
    "HITL_REJECTED_ACK_CONTENT",
    "HITL_MULTI_MARKER",
    "HITL_MULTI_TOOL_CALLS",
    "ASK_USER_FRUIT_FINAL_CONTENT",
    "ASK_USER_FRUIT_MARKER",
    "ASK_USER_FRUIT_PREFACE_CONTENT",
    "ASK_USER_FRUIT_TOOL_ARGS",
    "ASK_USER_FRUIT_TOOL_CALL_ID",
    "LANGGRAPH_V3_MARKER",
    "SCRIPTED_DOCUMENT_COMMANDS",
    "SEARCH_GROUP_COUNT",
    "SEARCH_GROUP_DOMAIN_COUNT",
    "SEARCH_GROUP_FINAL_CONTENT",
    "SEARCH_GROUP_MARKER",
    "SEARCH_GROUP_QUERIES",
    "SEARCH_GROUP_SOURCE_COUNT",
    "SEARCH_GROUP_TOOL",
    "MEMORY_FINAL_CONTENT",
    "MEMORY_PROPOSE_CONTENT",
    "MEMORY_PROPOSE_MARKER",
    "MEMORY_SAVE_CONTENT",
    "MEMORY_SAVE_MARKER",
    "SEARCH_RICH_FINAL_CONTENT",
    "SEARCH_RICH_MARKER",
    "SEARCH_RICH_QUERY",
    "SEARCH_SHOP_FINAL_CONTENT",
    "SEARCH_SHOP_MARKER",
    "SEARCH_SHOP_QUERY",
    "SLOW_STREAM_MARKER",
    "TOKEN_USAGE_CONTENT",
    "TOKEN_USAGE_MARKER",
    "TOKEN_USAGE_METADATA",
    "TOOL_GROUP_FINAL_CONTENT",
    "TOOL_GROUP_GROUPED_COUNT",
    "TOOL_GROUP_GROUPED_TOOL",
    "TOOL_GROUP_MARKER",
    "TOOL_GROUP_SEPARATE_TOOL",
    "UI_DATA_DEMO_FINAL_CONTENT",
    "UI_DATA_DEMO_MARKER",
    "UI_DATA_DEMO_TOOL_CALL_ID",
    "UI_DATA_DEMO_TOOL_NAME",
    "UI_DATA_KIND_BY_MARKER",
    "UI_DATA_TOOL_CALL_ID",
    "UI_DATA_TOOL_NAME",
    "VISUAL_SLOW_STREAM_MARKER",
]
