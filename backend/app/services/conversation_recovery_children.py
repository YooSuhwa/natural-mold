"""Prove which one-hop child outputs a native parent checkpoint will retain."""

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages
from app.agent_runtime.delegated_child_checkpoint import checked_child_id
from app.agent_runtime.delegated_child_control import task_lifecycles
from app.agent_runtime.recovery_stream import ChildScope
from app.agent_runtime.run_recovery_checkpoint import RecoveryCheckpointBlocked
from app.agent_runtime.runtime_config import AgentConfig
from app.chat_recovery.child_results import verified_child_return
from app.models.conversation_child_task import ConversationChildInstruction, ConversationChildTask
from app.models.conversation_run import ConversationRun


async def verified_child_scopes(
    db: AsyncSession,
    run: ConversationRun,
    cfg: AgentConfig,
    saver: BaseCheckpointSaver[Any],
    turn: Sequence[BaseMessage],
    pending_tasks: Mapping[str, str],
) -> dict[str, ChildScope]:
    if not cfg.subagents_config:
        return {}
    targets = task_lifecycles(cfg.subagents_config)
    arguments = {
        call["id"]: call["args"]
        for msg in turn
        if isinstance(msg, AIMessage)
        for call in msg.tool_calls
        if call["name"] == "task"
    }
    results = {msg.tool_call_id: msg for msg in turn if isinstance(msg, ToolMessage)}
    rows = (
        await db.scalars(
            select(ConversationChildTask).where(
                or_(
                    ConversationChildTask.run_id == run.id,
                    ConversationChildTask.current_run_id == run.id,
                )
            )
        )
    ).all()
    if rows and await db.scalar(
        select(ConversationChildInstruction.id)
        .where(
            ConversationChildInstruction.child_id.in_([row.id for row in rows]),
            ConversationChildInstruction.status.in_(("delivering", "review_required")),
        )
        .limit(1)
    ):
        raise RecoveryCheckpointBlocked("recovery_steer_unconfirmed")
    scopes: dict[str, ChildScope] = {}
    for row in rows:
        ns, call = row.checkpoint_ns, row.tool_call_id
        target = targets.get(row.role)
        if (
            row.run_id != run.id
            or row.current_run_id != run.id
            or not target
            or not target.recovery_pin
            or target.child_agent_id != row.child_agent_id
            or arguments.get(call, {}).get("subagent_type") != row.role
            or not ns.startswith("tools:")
            or "|" in ns
            or ns in scopes
        ):
            raise RecoveryCheckpointBlocked()
        saved = await saver.aget_tuple(
            {"configurable": {"thread_id": cfg.thread_id, "checkpoint_ns": ns}}
        )
        if (
            saved is None
            or saved.metadata.get("source") != "loop"
            or any(
                channel in ("__error__", "__interrupt__", "__resume__")
                for _, channel, _ in saved.pending_writes or ()
            )
        ):
            raise RecoveryCheckpointBlocked()
        head = checked_child_id(
            saved, run.conversation_id, run.id, cfg.org_context.tenant_id, ns, call
        )
        if not head:
            raise RecoveryCheckpointBlocked()
        # The parent owns the full result, including pending writes. Never feed the
        # truncated, redacted UI preview back to a model or rerun a terminal task.
        result = results.get(call)
        if call in pending_tasks and ns != f"tools:{pending_tasks[call]}":
            raise RecoveryCheckpointBlocked()
        if row.status == "completed":
            if row.checkpoint_id != head:
                raise RecoveryCheckpointBlocked()
            if result is None:
                # The child may have committed just before the parent could append
                # the tool write. Only a signed, plain text return is reconstructible.
                messages = await checkpoint_messages(saver, saved)
                text = next(
                    (
                        m.text.rstrip()
                        for m in reversed(messages)
                        if isinstance(m, AIMessage) and m.text.rstrip()
                    ),
                    "",
                )
                restored = verified_child_return(run, row, arguments[call], text)
                if restored is None:
                    raise RecoveryCheckpointBlocked()
                scopes[ns] = ChildScope(call, row.status, restored)
                continue
            if (
                result.status != "success"
                or result.name != "task"
                or not isinstance(result.artifact, dict)
                or result.artifact.get("checkpoint_ns") != ns
            ):
                raise RecoveryCheckpointBlocked()
        elif row.status in {"failed", "cancelled"}:
            # A cancelled dispatch returns an error without a subgraph artifact.
            # Its parent write must still belong to the task that was stopped.
            if not result or result.name != "task" or result.status != "error":
                raise RecoveryCheckpointBlocked()
        elif row.status != "running" or result is not None:
            raise RecoveryCheckpointBlocked()
        scopes[ns] = ChildScope(call, row.status)
    return scopes
