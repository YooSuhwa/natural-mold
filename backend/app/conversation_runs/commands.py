"""A command accepted for a run that another process starts.

An edit, a regeneration and an answer to a pending interrupt (an approval decision, an
``ask_user`` answer, a finished workflow) do not start from a plain message: they start
from a checkpoint and from what the client sent. The accepting transaction seals what the
client sent and binds it to the run as a claimed input, so a job only has to name the run
and that input. Whatever starts the run opens the command again and rebuilds the
execution from the checkpoint under the caller's current authorization.

What is stored is the command as it was submitted. Arguments the client saw masked stay
masked in storage; they are restored from the checkpoint when the run starts. The sealed
command is discarded once its run has ended.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.security.ag_ui_delivery_envelope import (
    DeliveryIdentity,
    InvalidDelivery,
    open_delivery,
    seal_delivery,
)

COMMAND_SOURCES: Final = ("edit", "regenerate", "resume")
_PURPOSE: Final = "conversation_run_inputs.command.v1"
_SEALED: Final = "sealed"
_RESPOND_FIELDS: Final = frozenset({"interrupt_id", "namespace", "response", "responses"})


class CommandUnavailable(ValueError):
    """The stored command can no longer be executed as it was accepted."""


def is_command(source: str) -> bool:
    return source in COMMAND_SOURCES


def _identity(
    context: OrgContext,
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    source: str,
    parent_run_id: uuid.UUID | None,
    checkpoint_id: str | None,
) -> DeliveryIdentity:
    return DeliveryIdentity(
        context.tenant_id,
        context.org_id,
        context.user_id,
        conversation_id,
        str(run_id),
        run_id,
        source,
        parent_run_id,
        checkpoint_id or "",
        purpose=_PURPOSE,
    )


async def store_command(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    *,
    payload: dict[str, JsonValue],
    checkpoint_id: str | None = None,
    attachment_ids: Sequence[uuid.UUID] = (),
) -> ConversationRunInput:
    """Bind the accepted command to its run, in the transaction that accepted the run."""
    from app.services.conversation_run_queue_persistence import persist_direct_input

    if not is_command(run.source) or (run.source == "resume") != (run.parent_run_id is not None):
        raise ValueError("only an edit, a regeneration or a resume is stored as a command")
    sealed = await seal_delivery(
        db,
        _identity(
            context,
            run_id=run.id,
            conversation_id=run.conversation_id,
            source=run.source,
            parent_run_id=run.parent_run_id,
            checkpoint_id=checkpoint_id,
        ),
        payload,
    )
    return await persist_direct_input(
        db,
        run=run,
        context=context,
        client_request_id=f"command:{run.id}",
        input_payload={_SEALED: sealed},
        attachment_ids=list(attachment_ids),
        source=run.source,
        checkpoint_id=checkpoint_id,
    )


async def store_fork(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    *,
    input_payload: dict[str, JsonValue],
    checkpoint_id: str,
    attachment_ids: Sequence[uuid.UUID],
) -> ConversationRunInput:
    """An edit or a regeneration: the submitted input and the checkpoint it forks from."""
    return await store_command(
        db,
        context,
        run,
        payload={"input": input_payload},
        checkpoint_id=checkpoint_id,
        attachment_ids=attachment_ids,
    )


async def store_respond(
    db: AsyncSession, context: OrgContext, run: ConversationRun, *, params: Any
) -> ConversationRunInput:
    """An answer to the parent run's pending interrupts, as it was submitted."""
    respond = params.model_dump(mode="json", include=_RESPOND_FIELDS, exclude_none=True)
    return await store_command(db, context, run, payload={"respond": respond})


async def discard_command(db: AsyncSession, run_id: uuid.UUID) -> None:
    """The run has ended: its sealed command is not kept."""
    await db.execute(
        update(ConversationRunInput)
        .where(
            ConversationRunInput.run_id == run_id,
            ConversationRunInput.source.in_(COMMAND_SOURCES),
        )
        .values(input_payload={})
        .execution_options(synchronize_session=False)
    )


@dataclass(slots=True)
class StoredCommand:
    """A command read back for the run it was accepted for."""

    source: str
    payload: dict[str, Any]
    checkpoint_id: str | None
    attachment_ids: list[uuid.UUID]
    parent: ConversationRun | None

    @property
    def restricted(self) -> bool:
        """A goal follow-up's resume runs without child agents, like the follow-up did."""
        parent = self.parent
        return parent is not None and bool(
            (parent.metadata_json or {}).get("goal_followup_input_id")
        )


async def load_command(
    db: AsyncSession, context: OrgContext, queued: ConversationRunInput, run_id: uuid.UUID
) -> StoredCommand:
    """Open the command bound to ``run_id``. The caller has authorized the run's scope."""
    row = (
        await db.execute(
            select(ConversationRun.source, ConversationRun.parent_run_id).where(
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == queued.conversation_id,
                private_run_predicate(context),
            )
        )
    ).one_or_none()
    sealed = queued.input_payload.get(_SEALED) if isinstance(queued.input_payload, dict) else None
    if row is None or row.source != queued.source or not isinstance(sealed, str):
        raise CommandUnavailable("the run has no stored command")
    try:
        payload = await open_delivery(
            db,
            _identity(
                context,
                run_id=run_id,
                conversation_id=queued.conversation_id,
                source=row.source,
                parent_run_id=row.parent_run_id,
                checkpoint_id=queued.checkpoint_id,
            ),
            sealed,
        )
        attachment_ids = [uuid.UUID(value) for value in queued.attachment_ids]
    except (InvalidDelivery, ValueError, TypeError) as exc:
        raise CommandUnavailable("the stored command cannot be opened") from exc
    if not isinstance(payload, dict):
        raise CommandUnavailable("the stored command is malformed")
    parent = None
    if row.parent_run_id is not None:
        parent = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == row.parent_run_id,
                ConversationRun.conversation_id == queued.conversation_id,
                private_run_predicate(context),
            )
        )
        if parent is None or parent.status != "interrupted":
            raise CommandUnavailable("the answered run no longer waits")
    return StoredCommand(row.source, payload, queued.checkpoint_id, attachment_ids, parent)


async def command_input(
    db: AsyncSession,
    command: StoredCommand,
    *,
    conversation: Conversation,
    context: OrgContext,
    cfg: AgentConfig,
) -> Any:
    """What the run's executor receives, rebuilt from the checkpoint as it is now."""
    if command.parent is not None:
        return await _respond_input(
            db, command, conversation=conversation, context=context, cfg=cfg
        )
    return await _fork_input(db, command, conversation=conversation, context=context)


async def _fork_input(
    db: AsyncSession, command: StoredCommand, *, conversation: Conversation, context: OrgContext
) -> dict[str, Any]:
    from app.authz.conversation_scope import require_conversation_agent_id
    from app.routers import conversation_agent_protocol_commands as protocol
    from app.routers.conversation_protocol_messages import messages_from_protocol_input
    from app.services.chat_resource_context_integration import (
        reauthorize_resource_context_payload,
    )
    from app.services.chat_resource_context_payload import (
        apply_frozen_resource_context,
        frozen_resource_context_from_payload,
        resource_context_user_message,
    )
    from app.services.chat_resource_context_sources import ResourceContextScope

    stored = command.payload.get("input")
    if not isinstance(stored, dict) or not command.checkpoint_id:
        raise CommandUnavailable("the stored fork is malformed")
    await reauthorize_resource_context_payload(
        db,
        ResourceContextScope(
            context=context,
            agent_id=require_conversation_agent_id(conversation),
            conversation_id=conversation.id,
        ),
        stored,
    )
    append = messages_from_protocol_input(stored)
    # The same builder the accepting process uses when it runs the fork itself.
    forked = await protocol._fork_overwrite_input(  # noqa: SLF001
        db=db,
        context=context,
        conversation_id=conversation.id,
        checkpoint_id=command.checkpoint_id,
        append_messages=append,
        drop_trailing_assistant=not append and not command.attachment_ids,
    )
    frozen = frozen_resource_context_from_payload(stored)
    if frozen is not None:
        forked = apply_frozen_resource_context(forked, frozen)
    return resource_context_user_message(forked)


async def _respond_input(
    db: AsyncSession,
    command: StoredCommand,
    *,
    conversation: Conversation,
    context: OrgContext,
    cfg: AgentConfig,
) -> Any:
    from app.agent_runtime.memory_paths import origin_run_path
    from app.routers.conversation_agent_protocol_contracts import AgentCommandParams
    from app.routers.conversation_agent_protocol_interrupts import load_run_interrupts
    from app.routers.conversation_agent_protocol_resume import (
        build_resume_payload,
        validate_resume_payload,
    )
    from app.routers.conversation_agent_protocol_resume_redaction import (
        RedactedResumeArgsUnavailable,
        restore_redacted_resume_payload,
    )
    from app.workflows.tool_waits import adapt_resume

    parent = command.parent
    stored = command.payload.get("respond")
    if parent is None or not isinstance(stored, dict) or _RESPOND_FIELDS.isdisjoint(stored):
        raise CommandUnavailable("the stored answer is malformed")
    try:
        resume = build_resume_payload(AgentCommandParams.model_validate(stored))
    except ValidationError as exc:
        raise CommandUnavailable("the stored answer is malformed") from exc
    # The answer was checked against these interrupts when it was accepted. It is checked
    # again: the checkpoint is what the resumed graph will actually read.
    interrupts = await load_run_interrupts(db, conversation, context, parent.id)
    if validate_resume_payload(resume, interrupts) is not None:
        raise CommandUnavailable("the answer no longer matches the pending interrupts")
    try:
        answer = await restore_redacted_resume_payload(
            conversation=conversation,
            resume=resume,
            pending_interrupts=interrupts,
            db=db,
            context=context,
        )
    except RedactedResumeArgsUnavailable as exc:
        raise CommandUnavailable("masked arguments cannot be restored") from exc
    # Plan 15 (5.2): a resumed schedule or API run keeps its path.
    cfg.run_path = await origin_run_path(db, parent)
    # 순번 23 W2c: a workflow step keeps its output schema and keeps waiting for the inbox.
    await adapt_resume(db, parent, cfg)
    return answer


__all__ = [
    "COMMAND_SOURCES",
    "CommandUnavailable",
    "StoredCommand",
    "command_input",
    "discard_command",
    "is_command",
    "load_command",
    "store_command",
    "store_fork",
    "store_respond",
]
