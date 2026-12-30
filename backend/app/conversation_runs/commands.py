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

A run accepted through the legacy SSE routes is marked with its protocol (run metadata):
whatever starts it uses the legacy executor and the legacy routes' own input rules, so
the stored events are the frames those routes have always sent.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.room_resume import CheckedRoomResume
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.security.ag_ui_delivery_envelope import (
    DeliveryIdentity,
    InvalidDelivery,
    admit_private_delivery,
    open_delivery,
)

COMMAND_SOURCES: Final = ("edit", "regenerate", "resume")
_PURPOSE: Final = "conversation_run_inputs.command.v1"
_SEALED: Final = "sealed"
_RESPOND_FIELDS: Final = frozenset({"interrupt_id", "namespace", "response", "responses"})
PROTOCOL_KEY: Final = "protocol"
LEGACY_PROTOCOL: Final = "sse"
LEGACY_METADATA: Final[dict[str, JsonValue]] = {PROTOCOL_KEY: LEGACY_PROTOCOL}


class CommandUnavailable(ValueError):
    """The stored command can no longer be executed as it was accepted."""


def is_command(source: str) -> bool:
    return source in COMMAND_SOURCES


def is_legacy(metadata: Mapping[str, Any] | None) -> bool:
    return (metadata or {}).get(PROTOCOL_KEY) == LEGACY_PROTOCOL


def command_identity(
    context: OrgContext,
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    source: str,
    parent_run_id: uuid.UUID | None,
    checkpoint_id: str | None,
) -> DeliveryIdentity:
    purpose = _PURPOSE
    if isinstance(context, RoomExecutionContext):
        if (
            source != "resume"
            or parent_run_id is None
            or conversation_id != context.conversation_id
        ):
            raise CommandUnavailable("the room has no stored resume")
        purpose = (
            f"conversation_run_inputs.room_resume.v1/{context.assignment_id}/{context.binding_id}"
        )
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
        purpose=purpose,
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

    if not is_command(run.source) or (run.source == "resume") != (run.parent_run_id is not None):
        raise ValueError("only an edit, a regeneration or a resume is stored as a command")
    sealed = await admit_private_delivery(
        db,
        command_identity(
            context,
            run_id=run.id,
            conversation_id=run.conversation_id,
            source=run.source,
            parent_run_id=run.parent_run_id,
            checkpoint_id=checkpoint_id,
        ),
        payload,
    )
    from app.conversation_runs.inbox import StartedInput, admit_inbox_post

    stored = await admit_inbox_post(
        db,
        StartedInput(
            run=run,
            context=context,
            client_request_id=f"command:{run.id}",
            input_payload={_SEALED: sealed},
            attachment_ids=list(attachment_ids),
            source=run.source,
            checkpoint_id=checkpoint_id,
        ),
    )
    return stored.queued


async def store_fork(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    *,
    input_payload: dict[str, JsonValue],
    checkpoint_id: str | None,
    attachment_ids: Sequence[uuid.UUID] = (),
    previous_answer: str | None = None,
) -> ConversationRunInput:
    """An edit or a regeneration: the submitted input and the checkpoint it forks from.

    ``previous_answer``: the answer a legacy regeneration replaces, for its guidance. A
    legacy edit of the first message forks from no checkpoint at all.
    """
    payload: dict[str, JsonValue] = {"input": input_payload}
    if previous_answer is not None:
        payload["previous_answer"] = previous_answer
    return await store_command(
        db,
        context,
        run,
        payload=payload,
        checkpoint_id=checkpoint_id,
        attachment_ids=attachment_ids,
    )


async def store_respond(
    db: AsyncSession, context: OrgContext, run: ConversationRun, *, params: Any
) -> ConversationRunInput:
    """An answer to the parent run's pending interrupts, as it was submitted.

    ``params``: the command's parameters, or their ``interrupt_id``/``response`` mapping.
    """
    respond = (
        dict(params)
        if isinstance(params, Mapping)
        else params.model_dump(mode="json", include=_RESPOND_FIELDS, exclude_none=True)
    )
    return await store_command(db, context, run, payload={"respond": respond})


async def has_unstarted_command(db: AsyncSession, conversation_id: uuid.UUID) -> bool:
    """Whether an accepted command of this conversation still waits to be started: it was
    accepted against the branch as it is, so the branch must not change under it."""
    pending = (
        select(ConversationRunInput.id)
        .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.status == "claimed",
            ConversationRunInput.source.in_(COMMAND_SOURCES),
            ConversationRun.status == "queued",
            ConversationRun.is_active.is_(True),
        )
    )
    return bool(await db.scalar(select(pending.exists())))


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
    legacy: bool = False
    run_id: uuid.UUID | None = None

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
            select(
                ConversationRun.source, ConversationRun.parent_run_id, ConversationRun.metadata_json
            ).where(
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == queued.conversation_id,
                private_run_predicate(context),
            )
        )
    ).one_or_none()
    if isinstance(context, RoomExecutionContext):
        from app.services.room_work_resume import verify_room_resume_input

        if row is None or row.source != "resume" or run_id != context.run_id:
            raise CommandUnavailable("the room has no stored resume")
        await verify_room_resume_input(db, context, queued)
    sealed = queued.input_payload.get(_SEALED) if isinstance(queued.input_payload, dict) else None
    if row is None or row.source != queued.source or not isinstance(sealed, str):
        raise CommandUnavailable("the run has no stored command")
    try:
        payload = await open_delivery(
            db,
            command_identity(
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
        if isinstance(context, RoomExecutionContext):
            parent = await db.get(ConversationRun, row.parent_run_id)
        else:
            parent = await db.scalar(
                select(ConversationRun).where(
                    ConversationRun.id == row.parent_run_id,
                    ConversationRun.conversation_id == queued.conversation_id,
                    private_run_predicate(context),
                )
            )
        if parent is None or parent.status != "interrupted":
            raise CommandUnavailable("the answered run no longer waits")
    return StoredCommand(
        row.source,
        payload,
        queued.checkpoint_id,
        attachment_ids,
        parent,
        legacy=is_legacy(row.metadata_json),
        run_id=run_id,
    )


@dataclass(frozen=True, slots=True)
class PreparedCommand:
    """What the run's executor receives, and how a rebuilt configuration is adjusted."""

    input_payload: Any
    config_transform: Callable[[AgentConfig], AgentConfig] | None = None


async def prepare_command(
    db: AsyncSession,
    command: StoredCommand,
    *,
    conversation: Conversation,
    context: OrgContext,
    cfg: AgentConfig,
) -> PreparedCommand:
    """Rebuild the command's execution from the checkpoint as it is now."""
    if command.parent is not None:
        from app.team.parking import RESUME, WAIT

        if WAIT in (command.parent.metadata_json or {}) or RESUME in command.payload:
            from app.services.execution_contract.identity import ContractError
            from app.team.wakeup import prepare_reply

            if not command.run_id or command.legacy or isinstance(context, RoomExecutionContext):
                raise CommandUnavailable("invalid team command")
            try:
                return PreparedCommand(
                    await prepare_reply(
                        db,
                        context,
                        command.run_id,
                        command.parent,
                        command.checkpoint_id,
                        command.payload,
                    )
                )
            except ContractError as exc:
                raise CommandUnavailable("stale team command") from exc
        answer = await _respond_input(
            db, command, conversation=conversation, context=context, cfg=cfg
        )
        if isinstance(answer, CheckedRoomResume):
            return PreparedCommand(answer.payload, answer.configure)
        return PreparedCommand(answer)
    if command.legacy:
        return await _legacy_fork(db, command, conversation=conversation, context=context)
    return PreparedCommand(
        await _fork_input(db, command, conversation=conversation, context=context)
    )


async def _legacy_fork(
    db: AsyncSession, command: StoredCommand, *, conversation: Conversation, context: OrgContext
) -> PreparedCommand:
    """The legacy edit and regeneration routes' own fork: no attachment or context input."""
    from langchain_core.messages import HumanMessage

    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.services.conversation_branch_service import with_regeneration_guidance
    from app.services.thread_branch_service import build_fork_overwrite_input

    stored = command.payload.get("input")
    if not isinstance(stored, dict):
        raise CommandUnavailable("the stored fork is malformed")
    messages = stored.get("messages") or []
    if not isinstance(messages, list) or not all(
        isinstance(m, dict) and isinstance(m.get("content"), str) for m in messages
    ):
        raise CommandUnavailable("the stored fork is malformed")
    append = [HumanMessage(content=m["content"]) for m in messages]
    saver = await conversation_checkpointer(str(conversation.id), context, db=db)
    thread_id = str(conversation.id)
    if append:
        forked = await build_fork_overwrite_input(
            saver, thread_id, command.checkpoint_id, append=list(append)
        )
    else:
        forked = await build_fork_overwrite_input(saver, thread_id, command.checkpoint_id)
    previous = command.payload.get("previous_answer")
    if not isinstance(previous, str):
        return PreparedCommand(forked)

    def guidance(resolved: AgentConfig) -> AgentConfig:
        return with_regeneration_guidance(
            resolved, SimpleNamespace(content=previous), forked["messages"].value
        )

    return PreparedCommand(forked, guidance)


async def _fork_input(
    db: AsyncSession, command: StoredCommand, *, conversation: Conversation, context: OrgContext
) -> dict[str, Any]:
    from app.authz.conversation_scope import require_conversation_agent_id
    from app.services.chat_resource_context_integration import reauthorize_resource_context_payload
    from app.services.chat_resource_context_sources import ResourceContextScope
    from app.services.conversation_fork_input import build_protocol_fork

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
    return await build_protocol_fork(
        db,
        context,
        conversation_id=conversation.id,
        checkpoint_id=command.checkpoint_id,
        stored=stored,
        has_attachments=bool(command.attachment_ids),
    )


async def _respond_input(
    db: AsyncSession,
    command: StoredCommand,
    *,
    conversation: Conversation,
    context: OrgContext,
    cfg: AgentConfig,
) -> Any:
    from app.agent_runtime.memory_paths import origin_run_path
    from app.schemas.conversation_resume import InputRespondParams
    from app.services.conversation_pending_interrupts import load_run_interrupts
    from app.services.conversation_resume_checkpoint_args import (
        RedactedResumeArgsUnavailable,
        restore_redacted_resume_payload,
    )
    from app.services.conversation_resume_decisions import decision_problem
    from app.services.conversation_resume_validation import (
        build_resume_payload,
        validate_resume_payload,
    )
    from app.workflows.tool_waits import adapt_resume

    parent = command.parent
    stored = command.payload.get("respond")
    if parent is None or not isinstance(stored, dict) or _RESPOND_FIELDS.isdisjoint(stored):
        raise CommandUnavailable("the stored answer is malformed")
    try:
        resume = build_resume_payload(InputRespondParams.model_validate(stored))
    except ValidationError as exc:
        raise CommandUnavailable("the stored answer is malformed") from exc
    if isinstance(context, RoomExecutionContext):
        from app.services.room_work_resume import prepare_room_resume_answer

        if cfg.run_path != "chat" or cfg.org_context != context:
            raise CommandUnavailable("the room resume has a different execution scope")
        return await prepare_room_resume_answer(db, context, parent, resume, command.payload)
    from app.services.chat.document_inputs import resume_documents_available

    if not await resume_documents_available(
        db, context, parent, {item.interrupt_id: item.response for item in resume.submitted}
    ):
        raise CommandUnavailable("The original document is no longer available")
    interrupts = await load_run_interrupts(db, conversation, context, parent.id)
    if command.legacy:
        target = next((i for i in interrupts if i["id"] == resume.interrupt_id), None)
        if target is None and len(interrupts) == 1:
            target = interrupts[0]
        if interrupts and (
            target is None or decision_problem(resume.input_payload, target["value"]) is not None
        ):
            raise CommandUnavailable("the answer no longer matches the pending interrupt")
        answer = resume.input_payload
    else:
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
    cfg.run_path = await origin_run_path(db, parent)
    await adapt_resume(db, parent, cfg)
    return answer


__all__ = [
    "COMMAND_SOURCES",
    "CommandUnavailable",
    "LEGACY_METADATA",
    "PreparedCommand",
    "StoredCommand",
    "discard_command",
    "has_unstarted_command",
    "is_command",
    "is_legacy",
    "load_command",
    "prepare_command",
    "store_command",
    "store_fork",
    "store_respond",
]
