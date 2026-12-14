"""Prove a plain child return across the gap before the parent checkpoint write."""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.messages import ToolMessage
from langgraph.types import Command

from app.chat_recovery.identity import recovery_digest
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun

_PROOFS = "recovery_child_results"


def plain_return(call_id: str, namespace: str, text: str) -> Command[Any]:
    return Command(
        update={
            "messages": [
                ToolMessage(
                    name="task",
                    content=text,
                    tool_call_id=call_id,
                    artifact={"checkpoint_ns": namespace},
                )
            ]
        }
    )


def _digest(tenant_id: UUID, child: ConversationChildTask, args: object, text: str) -> str:
    return recovery_digest(
        tenant_id,
        "child-return-v1",
        [
            str(child.run_id),
            str(child.id),
            str(child.child_agent_id),
            child.role,
            child.tool_call_id,
            child.checkpoint_ns,
            child.checkpoint_id,
            args,
            text,
        ],
    )


def record_child_return(
    run: ConversationRun, child: ConversationChildTask, args: object, text: str
) -> None:
    """The caller holds the run and child locks. No unredacted text goes into SQL metadata."""
    if not run.tenant_id or not child.checkpoint_id or child.run_id != run.id or not text:
        return
    metadata = run.metadata_json or {}
    proofs = metadata.get(_PROOFS, {})
    if not isinstance(proofs, dict):
        return
    try:
        digest = _digest(run.tenant_id, child, args, text)
    except (TypeError, ValueError):
        return
    run.metadata_json = {**metadata, _PROOFS: {**proofs, str(child.id): digest}}


@dataclass(frozen=True, slots=True)
class ChildReturn:
    child_id: UUID
    checkpoint_id: str
    text: str = field(repr=False)


def verified_child_return(
    run: ConversationRun,
    child: ConversationChildTask,
    args: object,
    text: str,
) -> ChildReturn | None:
    proofs = (run.metadata_json or {}).get(_PROOFS)
    if (
        not run.tenant_id
        or child.run_id != run.id
        or not child.checkpoint_id
        or not text
        or not isinstance(proofs, dict)
    ):
        return None
    proof = proofs.get(str(child.id))
    if not isinstance(proof, str):
        return None
    try:
        expected = _digest(run.tenant_id, child, args, text)
    except (TypeError, ValueError):
        return None
    if not hmac.compare_digest(proof.encode(), expected.encode()):
        return None
    return ChildReturn(child.id, child.checkpoint_id, text)
