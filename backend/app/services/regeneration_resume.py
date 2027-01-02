"""Give a run that goes on with a regenerated answer the note its first run had.

The sealed command is erased once its run stops, so the run keeps where the replaced answer
is, never what it says.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Final

from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.agent_runtime.memory_paths import origin_run
from app.agent_runtime.runtime.placed_context import has_answer, latest_question
from app.agent_runtime.runtime_config import AgentConfig
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_fork_checkpoints import saved_answer
from app.services.conversation_branch_service import with_regeneration_guidance

REGENERATED_KEY: Final = "regenerated_from"


def remember_regeneration(
    run: ConversationRun, payload: Any, answer: AIMessage | None, history: Sequence[BaseMessage]
) -> None:
    run.metadata_json = {
        **(run.metadata_json or {}),
        REGENERATED_KEY: {
            "checkpoint_id": payload["expected_head"],
            "answer_id": answer.id if answer else None,
            "question_id": latest_question(history),
            "added": has_answer(history),
        },
    }


async def continue_regeneration(
    db: AsyncSession, run: ConversationRun, cfg: AgentConfig
) -> AgentConfig:
    """An answer that cannot be read any more leaves the run without its note."""
    first = await origin_run(db, run) if run.source == "resume" else None
    source = (first.metadata_json or {}).get(REGENERATED_KEY) if first else None
    if not isinstance(source, dict):
        return cfg
    answer = None
    if answer_id := source.get("answer_id"):
        thread_id = str(run.conversation_id)
        answer = await saved_answer(
            await conversation_checkpointer(thread_id, cfg.org_context, db=db, goes_on=True),
            thread_id=thread_id,
            tenant_id=cfg.org_context.tenant_id,
            checkpoint_id=str(source.get("checkpoint_id")),
            answer_id=answer_id,
        )
        answer = await _as_the_model_may_read_it(run, cfg, answer) if answer else None
        if answer is None:
            return cfg
    told = with_regeneration_guidance(cfg, answer, added=source.get("added") is True)
    return replace(told, regenerated_question=source.get("question_id"))


async def _as_the_model_may_read_it(
    run: ConversationRun, cfg: AgentConfig, answer: AIMessage
) -> AIMessage | None:
    policy = admission_policy_for_run(run.metadata_json, cfg.org_context.tenant_id)
    if policy is None:
        return answer
    from app.conversation_gate.decisions import GateRejected
    from app.conversation_gate.history_ids import saved_history_scope
    from app.conversation_gate.history_messages import safe_history_message
    from app.conversation_gate.policy import saved_content_policy

    try:
        with saved_history_scope():
            checked = await safe_history_message(
                saved_content_policy(policy), answer, direction="ingress"
            )
    except GateRejected:
        return None
    return checked if isinstance(checked, AIMessage) else None
