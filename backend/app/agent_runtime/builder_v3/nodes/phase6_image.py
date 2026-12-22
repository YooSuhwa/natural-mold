from __future__ import annotations

from langgraph.types import interrupt

from app.agent_runtime.builder_v3.interrupts import BUILDER_REVIEW
from app.agent_runtime.builder_v3.nodes._helpers import (
    build_phase_complete,
    close_pending_tool_card,
    ensure_todos,
    parse_choice_response,
)
from app.agent_runtime.builder_v3.state import BuilderState


async def phase6_choice_propose(state: BuilderState) -> dict:
    return {}


async def phase6_image_generate(state: BuilderState) -> dict:
    return {}


def _finish_image_review(state: BuilderState, kind: str, *, confirm: bool = False) -> dict:
    close_msgs = close_pending_tool_card(
        state.get("pending_tool_call_id"), kind, "확정" if confirm else "skip"
    )
    summary = "에이전트 이미지 확정" if confirm else "이미지 생성 건너뜀"
    complete_msgs = build_phase_complete(
        6, ensure_todos(state), f"[Phase 6 완료] {summary}. 이제 Phase 7: 설정 저장을 진행합니다."
    )
    return {
        "messages": [*close_msgs, *complete_msgs],
        "image_url": state.get("image_url") if confirm else None,
        "current_phase": 7,
        "image_skipped": True,
        "pending_tool_call_id": None,
    }


def _switch_to_avatar(state: BuilderState, kind: str) -> dict:
    return {
        "messages": close_pending_tool_card(
            state.get("pending_tool_call_id"), kind, "새 방식으로 다시 고르기"
        ),
        "image_url": None,
        "image_skipped": False,
        "pending_tool_call_id": None,
    }


async def phase6_choice_wait(state: BuilderState) -> dict:
    response = interrupt({"type": "image_choice", BUILDER_REVIEW: True, "phase": 6})
    choice, _ = parse_choice_response(response)
    if choice in ("skip", "넘어가기", "넘어가"):
        return _finish_image_review(state, "image_choice")
    return _switch_to_avatar(state, "image_choice")


async def phase6_image_approval(state: BuilderState) -> dict:
    response = interrupt(
        {
            "type": "image_approval",
            BUILDER_REVIEW: True,
            "phase": 6,
            "image_url": state.get("image_url"),
        }
    )
    choice, _ = parse_choice_response(response, prompt_keys=("prompt",))
    if choice in ("confirm", "확정"):
        return _finish_image_review(state, "image_approval", confirm=True)
    if choice in ("skip", "넘어가기"):
        return _finish_image_review(state, "image_approval")
    return _switch_to_avatar(state, "image_approval")
