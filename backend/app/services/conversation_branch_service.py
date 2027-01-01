from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, NamedTuple

from langchain_core.messages import BaseMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.placed_context import has_answer, latest_question
from app.agent_runtime.runtime_config import AgentConfig
from app.database import TenantScoped

REGENERATE_PREVIOUS_ANSWER_LIMIT = 1200


class BranchCheckpointResolution(NamedTuple):
    found: bool
    checkpoint_id: str | None


def with_regeneration_guidance(
    cfg: AgentConfig,
    target_msg: Any,
    history: Sequence[BaseMessage] = (),
    *,
    added: bool = False,
) -> AgentConfig:
    """Make retry visibly useful without polluting persisted thread messages.

    ``history``: the chat up to what is answered again. ``added``: that was said after the
    question had its answer, which ``history`` shows too.
    """

    from app.agent_runtime.message_utils import content_to_text

    previous_answer = content_to_text(getattr(target_msg, "content", "")).strip()
    if len(previous_answer) > REGENERATE_PREVIOUS_ANSWER_LIMIT:
        previous_answer = previous_answer[:REGENERATE_PREVIOUS_ANSWER_LIMIT].rstrip() + "\n..."

    if added or has_answer(history):
        asked = "추가한 말"
        guidance = (
            "## 재생성 요청\n"
            "사용자가 아래 질문의 답을 받은 뒤 추가한 말의 답을 다시 써 달라고 했습니다. "
            "추가한 말에만 답하고, 그 위에 있는 답변은 다시 쓰지 마세요."
        )
    else:
        asked = "아래 질문"
        guidance = (
            "## 재생성 요청\n"
            "사용자가 바로 아래 질문의 답을 다시 써 달라고 했습니다. 아래 질문에만 답하고, "
            "이 안내보다 위에 있는 답변은 다시 쓰지 마세요."
        )
    if previous_answer:
        guidance += (
            " 정확성은 유지하되, 이전 답변과 다른 표현, 구조, 관점으로 쓰세요. 이전 답변을 그대로 "
            "반복하거나 문장 구조를 거의 복사하지 마세요.\n\n"
            f"### {asked}에 했던 이전 답변\n{previous_answer}"
        )
    return replace(cfg, regeneration_note=guidance, regenerated_question=latest_question(history))


async def resolve_branch_checkpoint(
    conversation_id: uuid.UUID,
    target_message_id: uuid.UUID,
    *,
    db: AsyncSession,
    context: TenantScoped,
    checkpoints: list | None = None,
) -> BranchCheckpointResolution:
    """Translate a frontend-exposed message UUID to a LangGraph fork checkpoint."""

    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.agent_runtime.message_utils import parse_msg_id
    from app.services.thread_branch_service import (
        _collect_checkpoints,
        rewind_to_checkpoint_before_message,
    )

    checkpointer = await conversation_checkpointer(str(conversation_id), context, db=db)
    if checkpoints is None:
        checkpoints = await _collect_checkpoints(checkpointer, str(conversation_id))
    target_uuid_str = str(target_message_id)
    raw_id: str | None = None
    for ck in checkpoints:
        for idx, msg in enumerate(ck.messages):
            raw = getattr(msg, "id", None)
            if str(parse_msg_id(raw, conversation_id, idx)) == target_uuid_str:
                raw_id = str(raw or f"synthetic-{idx}")
                break
        if raw_id is not None:
            break
    if raw_id is None:
        return BranchCheckpointResolution(found=False, checkpoint_id=None)
    checkpoint_id = await rewind_to_checkpoint_before_message(
        checkpointer, str(conversation_id), raw_id
    )
    return BranchCheckpointResolution(found=True, checkpoint_id=checkpoint_id)


def find_message_in_checkpoints(
    checkpoints: list,
    conversation_id: uuid.UUID,
    target_message_id: uuid.UUID,
) -> tuple[Any, int] | None:
    """Find a frontend-exposed message id across every branch checkpoint."""

    from app.agent_runtime.message_utils import parse_msg_id

    target_uuid_str = str(target_message_id)
    for ck in checkpoints:
        for idx, msg in enumerate(ck.messages):
            raw = getattr(msg, "id", None)
            if str(parse_msg_id(raw, conversation_id, idx)) == target_uuid_str:
                return msg, idx
    return None


def active_checkpoint_from_override(checkpoints: list, checkpoint_id: str | None) -> Any:
    """Resolve the conversation's active branch checkpoint to a concrete leaf."""

    from app.services.thread_branch_service import _build_tree_from_checkpoints

    tree = _build_tree_from_checkpoints(
        checkpoints,
        active_checkpoint_id=checkpoint_id,
    )
    active_id = tree.active_checkpoint_id
    if active_id is not None:
        for ck in checkpoints:
            if ck.checkpoint_id == active_id:
                return ck
    return checkpoints[0]
