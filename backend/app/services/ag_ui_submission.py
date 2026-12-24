"""Accept one protocol command and schedule the resulting durable work after commit."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import prepare_delivery_key
from app.conversation_gate.decisions import GateRejected
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.site import requires_task_worker, runs_on_worker
from app.credentials import connection_requirements as requirements
from app.credentials.oauth_refresh import after_company_keys
from app.dependencies import CurrentUser
from app.exceptions import AppError, ValidationError
from app.models.conversation import Conversation
from app.services.ag_ui_commands import AgUiRunBinding, find_or_reserve, has_command_receipt
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start import accept_start, wake_queued_start
from app.services.ag_ui_web_gate import check_new_web_post, prepare_web_intake, record_web_refusal
from app.services.conversation_run_queue_worker import _session_factory as queue_sessions
from app.services.moldy_context import validate_main_start

logger = logging.getLogger(__name__)


def _validate_version(version: str | None) -> None:
    if version is None or version == "1.0":
        return
    parts = re.fullmatch(r"([0-9]+)\.([0-9]+)", version)
    if parts is None:
        logger.warning("Unrecognized AG-UI version format; serving protocol 1.0")
    elif parts[1].lstrip("0") != "1":
        raise ValidationError("AG_UI_VERSION_UNSUPPORTED", "Unsupported AG-UI protocol major")
    elif parts[2].strip("0"):
        logger.warning("Consumer requested a newer AG-UI minor version; serving protocol 1.0")


@dataclass(frozen=True, slots=True)
class AcceptedCommand:
    binding: AgUiRunBinding
    created: bool


async def accept_ag_ui_command(
    db: AsyncSession,
    *,
    request: Request | None,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    run_input: RunAgentInput,
    wire_input: dict[str, object] | None = None,
    queue_order: tuple[int, int] | None = None,
    audit_metadata: Mapping[str, str] | None = None,
    before_commit: Callable[[AgUiRunBinding], Awaitable[None]] | None = None,
    approval_channel: str = "chat",
) -> AcceptedCommand:
    """Admit one command and commit it; the browser and the server submit through here (D13).

    ``request`` is ``None`` only for a command the server submits for the user, which never
    interrupts the active run or forks. ``queue_order`` keeps a server retry at the failed
    input's ``(priority, position)`` unless the gate's admission binds the place;
    ``audit_metadata`` joins the message audit row.
    ``before_commit`` runs last inside the admission transaction (the conversation
    execution lock still held); whatever it raises rolls the whole command back.
    ``approval_channel`` records where the user decided the approvals a resume answers.
    A server command's connection requirements stay internal: they are not a response.
    """
    if run_input.thread_id != str(conversation.id):
        raise ValidationError("AG_UI_THREAD_MISMATCH", "The thread ID must match the conversation")
    if not 1 <= len(run_input.run_id) <= 200 or any(
        unicodedata.category(character) in {"Cc", "Cs"} for character in run_input.run_id
    ):
        raise ValidationError("AG_UI_INVALID_RUN_ID", "Invalid public run identifier")
    _validate_version(run_input.protocol_version)
    conversation_id = conversation.id
    web_intake = None
    try:
        digest = ag_ui_request_digest(wire_input if wire_input is not None else run_input)
        worker_available = False
        props = run_input.forwarded_props
        controls = props.get("moldy") if isinstance(props, dict) else None
        if run_input.resume or (
            isinstance(controls, dict) and controls.get("operation") in ("edit", "regenerate")
        ):
            worker_available = await requires_task_worker(
                db, conversation_id, conversation.source
            ) or await runs_on_worker(queue_sessions())
            await prepare_delivery_key(db, context)
        web_intake, replay_only = await prepare_web_intake(db, context, conversation, run_input)
        checked = None
        if web_intake is not None:
            try:
                checked = await check_new_web_post(db, web_intake, context, run_input)
            except (AppError, HTTPException):
                if not isinstance(controls, dict) or controls.get("operation") != "retry":
                    raise
                await db.rollback()
                if not await has_command_receipt(db, context, conversation_id, run_input.run_id):
                    raise
                replay_only = True
        admission = await find_or_reserve(
            db,
            context,
            conversation_id,
            run_input.run_id,
            digest,
            prohibit_original=bool(
                (checked and checked.prohibit_original)
                or run_input.resume
                or (
                    isinstance(controls, dict)
                    and controls.get("operation") in ("edit", "regenerate")
                )
            ),
            replay_only=replay_only,
        )
        binding = admission.existing
        main = None
        if request is not None and not run_input.resume:
            main = await validate_main_start(
                db, context, conversation_id, controls, replay=binding is not None
            )
        if (
            binding is not None
            and binding.input_id
            and isinstance(controls, dict)
            and (
                "main" in controls
                or "composerRefs" in controls
                or controls.get("operation") == "retry"
            )
        ):
            from app.services.moldy_selections import recheck_receipt

            await recheck_receipt(db, context, conversation_id, binding.input_id, main)
        if main and binding and binding.run_id and not binding.input_id:
            from app.services.moldy_forks import recheck_fork

            await recheck_fork(db, context, conversation, main, binding.run_id)
        if binding is None:
            if run_input.resume:
                from app.services.ag_ui_accept_resume import accept_resume

                binding = await accept_resume(
                    db,
                    context=context,
                    user=user,
                    conversation=conversation,
                    request=request,
                    entries=run_input.resume,
                    admission=admission,
                    audit_metadata=audit_metadata,
                    approval_channel=approval_channel,
                )
            else:
                if checked:
                    conversation = await require_private_conversation(db, conversation_id, context)
                binding = await accept_start(
                    db=db,
                    context=context,
                    user=user,
                    conversation=conversation,
                    request=request,
                    run_input=run_input,
                    admission=admission,
                    intake=web_intake,
                    checked=checked,
                    queue_order=queue_order,
                    audit_metadata=audit_metadata,
                )
            if worker_available and binding.input_id is None and binding.run_id is not None:
                await enqueue_run(db, context, run_id=binding.run_id)
        if before_commit is not None:
            await before_commit(binding)
        await db.commit()
    except GateRejected as exc:
        await db.rollback()
        if web_intake is not None:
            await record_web_refusal(db, web_intake, context, exc.reason)
        raise
    except AppError as exc:
        published = request is not None and requirements.requirements_of(exc)
        agent_id = conversation.agent_id if published else None
        await db.rollback()
        if agent_id is not None:
            from app.services.connection_publish import publish_for_agent

            await publish_for_agent(db, context, agent_id, exc)
        raise
    except Exception:
        await db.rollback()
        raise
    return AcceptedCommand(binding, admission.existing is None)


@after_company_keys
async def submit_ag_ui_run(
    db: AsyncSession,
    *,
    request: Request,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    run_input: RunAgentInput,
    wire_input: dict[str, object] | None = None,
    before_commit: Callable[[AgUiRunBinding], Awaitable[None]] | None = None,
    approval_channel: str = "chat",
) -> AgUiRunBinding:
    conversation_id = conversation.id
    accepted = await accept_ag_ui_command(
        db,
        request=request,
        context=context,
        user=user,
        conversation=conversation,
        run_input=run_input,
        wire_input=wire_input,
        before_commit=before_commit,
        approval_channel=approval_channel,
    )
    binding = accepted.binding
    if accepted.created:
        try:
            if binding.input_id is not None:
                await wake_queued_start(request, conversation_id)
            elif binding.run_id is not None:
                from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run

                await dispatch_ag_ui_run(binding.run_id)
        except Exception as exc:
            logger.warning(
                "Committed AG-UI command awaits worker recovery (%s)",
                type(exc).__name__,
                extra={
                    "conversation_id": str(conversation_id),
                },
            )
        wait_id = getattr(request.state, "tool_connection_wait_id", None)
        if wait_id is not None:
            from app.services.tool_connection_waits import notify_wait_owners

            await notify_wait_owners(db, wait_id)
    return binding
