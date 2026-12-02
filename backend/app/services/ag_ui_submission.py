"""Accept one protocol command and schedule the resulting durable work after commit."""

from __future__ import annotations

import logging
import re
import unicodedata

from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import prepare_delivery_key
from app.conversation_gate.decisions import GateRejected
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.site import requires_task_worker, runs_on_worker
from app.dependencies import CurrentUser
from app.exceptions import AppError, ValidationError
from app.models.conversation import Conversation
from app.services.ag_ui_commands import AgUiRunBinding, find_or_reserve, has_command_receipt
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start import accept_start, wake_queued_start
from app.services.ag_ui_web_gate import check_new_web_post, prepare_web_intake, record_web_refusal
from app.services.conversation_run_queue_worker import _session_factory as queue_sessions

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


async def submit_ag_ui_run(
    db: AsyncSession,
    *,
    request: Request,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    run_input: RunAgentInput,
    wire_input: dict[str, object] | None = None,
) -> AgUiRunBinding:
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
        # Reservation acquires the same execution proof reused by forks and approvals.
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
                # Another client may have committed this retry and advanced the latest run
                # during the detached check. Only the original, authorized receipt can win.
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
            prohibit_original=bool(checked and checked.prohibit_original),
            replay_only=replay_only,
        )
        binding = admission.existing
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
                )
            if worker_available and binding.input_id is None and binding.run_id is not None:
                # Forks and resumes already have a physical run. Its job and sealed
                # delivery must survive the same commit, including a lost local wake.
                await enqueue_run(db, context, run_id=binding.run_id)
        await db.commit()
    except GateRejected as exc:
        await db.rollback()
        if web_intake is not None:
            await record_web_refusal(db, web_intake, context, exc.reason)
        raise
    except Exception:
        await db.rollback()
        raise

    if admission.existing is None:
        # Both paths are durable. A failed local wake leaves work for the existing
        # recovery sweep, including a server restart immediately after the commit.
        try:
            if binding.input_id is not None:
                await wake_queued_start(request, conversation_id)
            elif binding.run_id is not None:
                from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run

                await dispatch_ag_ui_run(binding.run_id)
        except Exception as exc:
            # The request is committed. Response attachment can now observe execution
            # by another process. Avoid exposing runtime payloads from exception strings.
            logger.warning(
                "Committed AG-UI command awaits worker recovery (%s)",
                type(exc).__name__,
                extra={
                    "conversation_id": str(conversation_id),
                },
            )
    return binding
