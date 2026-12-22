"""Phase 7 — 에이전트 설정 저장 (자동, LLM 불필요).

draft_config 조립 → DB(builder_session)에 저장 → status=PREVIEW.
DraftConfigCard ToolMessage emit + Phase 8로 자동 진행.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent_runtime.builder_v3.nodes._helpers import (
    build_phase_complete,
    ensure_todos,
    make_tool_card,
)
from app.agent_runtime.builder_v3.session_scope import require_execution_session, state_tenant
from app.agent_runtime.builder_v3.state import BuilderState
from app.database import async_session as async_session_factory
from app.database import tenant_session
from app.exceptions import AppError
from app.schemas.builder import (
    AgentCreationIntent,
    BuilderStatus,
    DraftAgentConfig,
    MiddlewareRecommendation,
    ToolRecommendation,
)

logger = logging.getLogger(__name__)


def _build_draft(state: BuilderState) -> DraftAgentConfig:
    intent_dict = state.get("intent") or {}
    intent = AgentCreationIntent(**intent_dict)
    tools = [ToolRecommendation(**t) for t in state.get("tools") or []]
    mws = [MiddlewareRecommendation(**m) for m in state.get("middlewares") or []]
    return DraftAgentConfig(
        name=intent.agent_name,
        name_ko=intent.agent_name_ko,
        description=intent.agent_description,
        system_prompt=state.get("system_prompt") or "",
        tools=[t.tool_name for t in tools],
        middlewares=[m.middleware_name for m in mws],
        model_name=state.get("default_model_name", ""),
        primary_task_type=intent.primary_task_type,
        use_cases=list(intent.use_cases),
        identity_mode=intent.identity_mode,
    )


def _draft_payload(state: BuilderState, draft: DraftAgentConfig) -> dict[str, Any]:
    payload: dict[str, Any] = draft.model_dump(mode="json")
    payload["image_url"] = state.get("image_url")
    appearance = state.get("avatar_appearance")
    if appearance:
        uploaded = bool(state.get("avatar_uploaded") and state.get("avatar_upload_id"))
        payload["avatar"] = {
            "appearance": appearance,
            "upload_id": state.get("avatar_upload_id") if uploaded else None,
            "capture_version": state.get("avatar_capture_version") if uploaded else None,
        }
    return payload


async def _persist_session(
    state: BuilderState,
    draft: DraftAgentConfig,
) -> None:
    """builder_session에 phase 결과를 저장하고 status=PREVIEW로 전환."""
    try:
        async with tenant_session(state_tenant(state), maker=async_session_factory) as db:
            row = await require_execution_session(db, state)
            row.draft_config = _draft_payload(state, draft)
            row.system_prompt = draft.system_prompt
            row.tools_result = list(state.get("tools") or [])
            row.middlewares_result = list(state.get("middlewares") or [])
            row.current_phase = 7
            row.status = BuilderStatus.PREVIEW
            await db.commit()
    except AppError:
        raise
    except Exception:  # pragma: no cover
        logger.warning("Phase 7 persist failed", exc_info=True)


async def phase7_save(state: BuilderState) -> dict:
    draft = _build_draft(state)
    draft_dict = _draft_payload(state, draft)

    await _persist_session(state, draft)

    msgs, _ = make_tool_card(
        "draft_config_card",
        {
            "phase": 7,
            "title": "에이전트 설정 미리보기",
            "draft": draft_dict,
            "image_url": state.get("image_url"),
        },
        intro_text="모든 정보를 종합하여 에이전트 설정을 준비했습니다.",
    )

    complete_msgs = build_phase_complete(
        7,
        ensure_todos(state),
        "[Phase 7 완료] 설정 저장 완료. 마지막으로 최종 확인 후 빌드합니다.",
    )

    return {
        "messages": list(msgs) + list(complete_msgs),
        "draft_config": draft_dict,
        "current_phase": 8,
    }
