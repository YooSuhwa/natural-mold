"""Builder v3 — BuilderState TypedDict + Phase 정의.

LangGraph StateGraph가 사용하는 상태. messages는 add_messages reducer로 누적,
나머지는 단순 덮어쓰기 (default reducer).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

PhaseStatus = Literal["pending", "in_progress", "completed"]
PhaseId = Literal[1, 2, 3, 4, 5, 6, 7, 8]


PHASE_DEFINITIONS: list[dict[str, Any]] = [
    {"id": 1, "name": "프로젝트 초기화", "label_en": "Project Initialization"},
    {"id": 2, "name": "사용자 의도 분석", "label_en": "Intent Analysis"},
    {"id": 3, "name": "도구 추천", "label_en": "Tool Recommendation"},
    {"id": 4, "name": "실행 보조 기능 추천", "label_en": "Middleware Recommendation"},
    {"id": 5, "name": "시스템 프롬프트 작성", "label_en": "System Prompt"},
    {"id": 6, "name": "에이전트 아바타 만들기", "label_en": "Agent Avatar"},
    {"id": 7, "name": "에이전트 설정 저장", "label_en": "Save Configuration"},
    {"id": 8, "name": "에이전트 빌드", "label_en": "Build Agent"},
]


class PhaseTodo(TypedDict):
    """Phase 진행 상황 카드의 단일 항목."""

    id: int
    name: str
    status: PhaseStatus


class BuilderState(TypedDict, total=False):
    """LangGraph StateGraph가 관리하는 빌더 세션 상태.

    `total=False`로 모든 키를 optional로 두어, 노드가 부분 업데이트만 반환해도 됨.
    """

    messages: Annotated[list[BaseMessage], add_messages]

    todos: list[PhaseTodo]

    user_request: str

    user_id: str
    session_id: str
    org_id: str
    tenant_id: str
    tools_catalog: list[dict[str, Any]]
    middlewares_catalog: list[dict[str, Any]]
    default_model_name: str
    project_path: str

    intent: dict[str, Any] | None
    tools: list[dict[str, Any]]
    middlewares: list[dict[str, Any]]
    system_prompt: str | None
    image_url: str | None
    draft_config: dict[str, Any] | None

    current_phase: int

    last_revision_message: str | None

    intent_confirmed: bool
    phase2_name_options: list[str]

    image_skipped: bool

    avatar_card_id: str | None
    proposal_revision: int | None
    avatar_proposal: dict[str, Any] | None
    avatar_excluded: list[dict[str, str]]
    avatar_upload_id: str | None
    avatar_appearance: dict[str, str] | None
    avatar_uploaded: bool
    avatar_capture_version: int | None

    pending_tool_call_id: str | None

    last_router_decision: str | None

    completed: bool
    agent_id: str | None
    error_message: str | None


def initial_todos() -> list[PhaseTodo]:
    """8개 phase 초기 상태 (모두 pending)."""
    return [{"id": p["id"], "name": p["name"], "status": "pending"} for p in PHASE_DEFINITIONS]


def get_phase_name(phase_id: int) -> str:
    for p in PHASE_DEFINITIONS:
        if p["id"] == phase_id:
            return str(p["name"])
    return f"Phase {phase_id}"
