from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.pregel._task_status import read_task_statuses
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages
from app.approvals.call_matching import matching_positions
from app.authz.org_context import OrgContext
from app.models.conversation import Conversation
from app.services.conversation_resume_redaction import (
    REDACTED_PLACEHOLDER as REDACTED_PLACEHOLDER,
)
from app.services.conversation_resume_redaction import (
    RedactedResumeArgsUnavailable as RedactedResumeArgsUnavailable,
)
from app.services.conversation_resume_redaction import (
    action_requests as _action_requests,
)
from app.services.conversation_resume_redaction import (
    restore_redacted_response as _restore_redacted_response,
)
from app.services.conversation_resume_types import ResumePayload, ThreadInterrupt
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def restore_redacted_resume_payload(
    *,
    conversation: Conversation,
    resume: ResumePayload,
    pending_interrupts: list[ThreadInterrupt],
    db: AsyncSession,
    context: OrgContext,
) -> Any:
    if not _resume_contains_edit(resume.input_payload):
        return resume.input_payload

    raw_actions = await _raw_pending_actions_by_interrupt(
        conversation, pending_interrupts, db=db, context=context
    )
    restored_by_interrupt: dict[str, Any] = {}
    for submitted in resume.submitted:
        restored_by_interrupt[submitted.interrupt_id] = _restore_redacted_response(
            submitted.response,
            raw_actions.get(submitted.interrupt_id, []),
        )

    if isinstance(resume.input_payload, Mapping) and any(
        submitted.interrupt_id in resume.input_payload for submitted in resume.submitted
    ):
        return {
            str(interrupt_id): restored_by_interrupt.get(str(interrupt_id), response)
            for interrupt_id, response in resume.input_payload.items()
        }
    if resume.submitted:
        return restored_by_interrupt.get(resume.submitted[0].interrupt_id, resume.input_payload)
    return resume.input_payload


def _resume_contains_edit(value: Any) -> bool:
    if isinstance(value, Mapping):
        if value.get("type") == "edit":
            return True
        return any(_resume_contains_edit(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return any(_resume_contains_edit(item) for item in value)
    return False


async def _raw_pending_actions_by_interrupt(
    conversation: Conversation,
    pending_interrupts: list[ThreadInterrupt],
    *,
    db: AsyncSession,
    context: OrgContext,
) -> dict[str, list[dict[str, Any]]]:
    from app.agent_runtime.conversation_checkpointer import (
        conversation_checkpointer,
        deferred_saver,
    )

    thread = str(conversation.id)
    open_saver = await conversation_checkpointer(thread, context, db=db, saver=deferred_saver)
    shown = {item["id"]: _action_requests(item["value"]) for item in pending_interrupts}
    try:
        saver = open_saver()
        root = await saver.aget_tuple({"configurable": {"thread_id": thread, "checkpoint_ns": ""}})
        if root is not None:
            for ident, actions in shown.items():
                if actions:
                    shown[ident] = await _asking_tool_calls(
                        saver, root, thread, str(context.tenant_id), ident, actions
                    )
    except Exception:
        return shown
    return shown


async def _asking_tool_calls(
    saver: BaseCheckpointSaver[Any],
    saved: CheckpointTuple,
    thread: str,
    tenant: str,
    ident: str,
    shown: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Follow only the task that propagated this interrupt to its parent graph."""
    namespace = ""
    value = None
    while True:
        where = saved.config.get("configurable", {})
        if (
            where.get("thread_id") != thread
            or where.get("checkpoint_ns") != namespace
            or where.get("checkpoint_id") != saved.checkpoint.get("id")
            or saved.metadata.get(CHECKPOINT_TENANT_KEY) not in (None, tenant)
        ):
            return shown
        slots = [
            (task_id, item.value)
            for task_id, task in read_task_statuses(saved.pending_writes or ()).items()
            for item in task.pending_interrupts
            if item.id == ident
        ]
        if len(slots) != 1:
            return shown
        [(task_id, value)] = slots
        below = f"{namespace}|tools:{task_id}" if namespace else f"tools:{task_id}"
        child = await saver.aget_tuple(
            {"configurable": {"thread_id": thread, "checkpoint_ns": below}}
        )
        if child is None:
            break
        parent = child.metadata.get("parents", {}).get(namespace)
        if parent is not None and parent != saved.checkpoint.get("id"):
            return shown
        saved, namespace = child, below

    if not isinstance(value, Mapping):
        return shown
    actions = _action_requests(value)
    if len(actions) != len(shown) or any(
        raw["name"] != visible["name"] for raw, visible in zip(actions, shown, strict=True)
    ):
        return shown
    if not _contains_redaction(actions):
        return actions

    messages = await checkpoint_messages(saver, saved)
    message = next((msg for msg in reversed(messages) if isinstance(msg, AIMessage)), None)
    if message is None:
        return actions
    return _unique_match(value["action_requests"], message.tool_calls) or actions


def _contains_redaction(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_contains_redaction(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_redaction(item) for item in value)
    return value == REDACTED_PLACEHOLDER


def _unique_match(
    actions: Sequence[Mapping[str, Any]],
    calls: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    """A tool can be called twice with approval requested for only one call."""
    ids = [action.get("tool_call_id", action.get("id")) for action in actions]
    if any(ident is not None for ident in ids):
        if not all(isinstance(ident, str) and ident for ident in ids) or len(set(ids)) != len(ids):
            return None
        calls = [call for call in calls if call.get("id") in ids]
        if [call.get("id") for call in calls] != ids:
            return None
    positions = matching_positions([(a["name"], a["args"]) for a in actions], calls)
    if positions is None:
        return None
    return [{"name": calls[i]["name"], "args": calls[i]["args"]} for i in positions]
