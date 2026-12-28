from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from functools import partial
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from app.agent_runtime.memory_paths import origin_run_path
from app.agent_runtime.run_error_codes import ROOM_BUDGET_RUN_CODES, run_error_code
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_input_scope import conversation_input_parent
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_peer_sender import ROOM_HANDOFF, ROOM_PEER_QUESTION
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_parent_scoped
from app.chat_recovery.admitted_resume import admitted_resume
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_runs import commands
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.site import requires_task_worker, runs_held_by_workers
from app.conversation_runs.sources import AGENT_SOURCES
from app.credentials import connection_requirements as requirements
from app.credentials.oauth_refresh import after_company_keys
from app.credentials.run_resolution import connections_strict
from app.exceptions import AppError
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    admission_policy_for_run,
    queue_admission_policy,
)
from app.jobs.registry import JobDeferred
from app.models.conversation import INDEPENDENT_JOB_SOURCE, ROOM_SOURCE, Conversation
from app.models.conversation_run import RUN_TERMINAL_STATUSES, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.user import User
from app.schemas.conversation_graph_input import INBOX_INPUT_MARKER
from app.services import conversation_run_queue_worker_metadata as metadata
from app.services import conversation_run_service
from app.services.chat_resource_context_integration import (
    reauthorize_resource_context_payload,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.connection_resume import resume_left_out, store_connection
from app.services.conversation_run_worker import RunTaskAlreadyRegisteredError
from app.services.room_queue_binding import room_start_deferred
from app.services.room_work_budget import RoomBudgetExceeded
from app.services.run_model_routing import decide_run_model, needs_choice, routed_model_id

logger = logging.getLogger("app.services.conversation_run_queue_worker")


def facade_attr(name: str) -> Any:
    """Resolve a patchable name on the queue worker facade at call time."""
    from app.services import conversation_run_queue_worker

    return getattr(conversation_run_queue_worker, name)


def _defer_room_start(error: Exception, source: str, expected_run_id: uuid.UUID | None) -> bool:
    if source != ROOM_SOURCE or not isinstance(error, AppError) or not room_start_deferred(error):
        return False
    if expected_run_id is not None:
        raise JobDeferred from error
    return True


async def launch_claimed_input(input_id: uuid.UUID) -> ConversationRun | None:
    """Reauthorize detached execution independently of its claim or HTTP request.

    A claim that was handed to the workers (it has a ``conversation.run`` job) is theirs
    to launch: this process leaves it alone, also when it recovers after a restart.
    """
    with fresh_run_decision_scope():
        return await _launch_with_model(input_id, leave_to_workers=True)


async def launch_claimed_input_here(
    input_id: uuid.UUID, *, expected_run_id: uuid.UUID | None = None
) -> ConversationRun | None:
    """Launch in this process: the worker that holds the run's job."""
    with fresh_run_decision_scope():
        return await _launch_with_model(input_id, expected_run_id=expected_run_id)


class _ModelUndecided(Exception):
    """The start is allowed, and the company wants a model chosen for this question first."""


async def _launch_with_model(input_id: uuid.UUID, **options: Any) -> ConversationRun | None:
    """Choose between two starts, so the question is read only after the first one was allowed.

    No session is open while a model classifies the question, and the second start asks for
    permission again.
    """
    try:
        return await _launch_claimed_input(input_id, **options)
    except _ModelUndecided:
        scope = await facade_attr("_input_company")(input_id)
        if scope is not None:
            await decide_run_model(partial(facade_attr("_company_session"), scope), input_id)
    with fresh_run_decision_scope():
        return await _launch_claimed_input(input_id, model_decided=True, **options)


@after_company_keys
async def _launch_claimed_input(
    input_id: uuid.UUID,
    *,
    leave_to_workers: bool = False,
    expected_run_id: uuid.UUID | None = None,
    model_decided: bool = False,
) -> ConversationRun | None:
    registry = facade_attr("get_run_task_registry")()
    cfg: AgentConfig | None = None
    error_code: str | None = None
    connection: list[dict[str, Any]] = []
    scope = await facade_attr("_input_company")(input_id)
    if scope is None:
        return None
    async with facade_attr("_company_session")(scope) as db:
        identity = await metadata.load_queue_input_identity(db, input_id)
        if identity is None or identity.run_id is None or identity.status != "claimed":
            return None
        if expected_run_id is not None and identity.run_id != expected_run_id:
            return None
        if leave_to_workers and await runs_held_by_workers(
            db, [identity.run_id], facade_attr("_session_factory")()
        ):
            return None
        run = await db.scalar(
            select(ConversationRun)
            .where(ConversationRun.id == identity.run_id)
            .options(*metadata.RUN_IDENTITY_OPTIONS)
            .execution_options(autoflush=False)
        )
        if run is None:
            return None
        try:
            target = await metadata.authorize_queue_target(db, identity, run)
            if run.execution_contract_version:
                from app.authz.execution_mode import available

                if not available(target.context.tenant_id, target.context.org_id):
                    return None
            if identity.agent_id is None:
                raise metadata.QueueBindingInvalidError
            await require_agent_run(target.context, identity.agent_id)
            await load_agent_tree_for_execution(
                db, AgentExecutionTarget(identity.agent_id, target.context, run=True)
            )
        except RoomBudgetExceeded as exc:
            await db.rollback()
            await _fail_claimed_input(
                input_id,
                error_code=run_error_code(exc, "queue_rehydrate_failed"),
                expected_run_id=identity.run_id,
            )
            return None
        except metadata.QueueBindingInvalidError:
            await db.rollback()
            await _fail_claimed_input(
                input_id, error_code="queue_binding_invalid", expected_run_id=identity.run_id
            )
            return None
        except AppError as exc:
            if _defer_room_start(exc, identity.conversation_source, expected_run_id) or (
                exc.code == "authz_unavailable"
            ):
                return None
            from app.services.conversation_goal_worker import stop_reservations_on_denial

            if identity.conversation_source == ROOM_SOURCE:
                error_code = "authority_revoked"
            else:
                await stop_reservations_on_denial(db, identity.conversation_id, scope, exc)
                is_active = await db.scalar(
                    select(User.is_active).where(User.id == identity.user_id)
                )
                error_code = (
                    "queue_user_unavailable" if is_active is not True else "queue_rehydrate_failed"
                )
            await db.commit()
            await _fail_claimed_input(
                input_id, error_code=error_code, expected_run_id=identity.run_id
            )
            return run
        if (
            identity.conversation_source == INDEPENDENT_JOB_SOURCE
            and run.status in RUN_TERMINAL_STATUSES
        ):
            return run
        if identity.conversation_source == ROOM_SOURCE and run.status != "queued":
            return run
        local_task = registry.get(target.run.id)
        if local_task is not None and not local_task.done():
            return target.run
        user = await db.get(User, identity.user_id)
        row = (
            await db.execute(
                private_parent_scoped(
                    select(
                        ConversationRunInput,
                        Conversation.active_branch_checkpoint_id,
                        Conversation.source,
                    )
                    .select_from(ConversationRunInput)
                    .where(
                        ConversationRunInput.id == input_id,
                        ConversationRunInput.run_id == run.id,
                        ConversationRunInput.status == "claimed",
                        Conversation.source == identity.conversation_source,
                    ),
                    conversation_input_parent(),
                    target.context,
                )
            )
        ).one_or_none()
        if row is None or user is None or row[0].agent_id is None:
            db.expunge(run)
            await db.rollback()
            await _fail_claimed_input(
                input_id, error_code="queue_rehydrate_failed", expected_run_id=identity.run_id
            )
            return run
        queued, selected, source = row
        context = target.context
        if leave_to_workers and await requires_task_worker(db, queued.conversation_id, source):
            await enqueue_run(db, context, run_id=run.id, input_id=input_id)
            await db.commit()
            return None
        current_user = metadata.queue_current_user(user)
        input_payload: Any = queued.input_payload
        admitted_parent = None
        command = None
        config_transform = None
        run_metadata = await db.scalar(
            select(ConversationRun.metadata_json).where(ConversationRun.id == run.id)
        )
        legacy = commands.is_legacy(run_metadata)
        protected = ADMISSION_METADATA_KEY in (run_metadata or {})
        try:
            gate = await queue_admission_policy(db, queued, context, conversation_source=source)
            from app.services import moldy_results

            returning = await moldy_results.is_result(db, context, queued)
            if returning:
                policy = await moldy_results.verify_admission(db, context, queued)
                input_payload = await moldy_results.result_payload(db, context, queued)
            if gate != admission_policy_for_run(run_metadata, context.tenant_id):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            if commands.is_command(queued.source):
                command = await commands.load_command(db, context, queued, run.id)
            else:
                from app.services.ag_ui_queue_edit import validate_ag_ui_queue_delivery

                await validate_ag_ui_queue_delivery(
                    db, context, queued, selected_checkpoint_id=selected, conversation_source=source
                )
            if not (model_decided or returning) and await needs_choice(db, input_id):
                raise _ModelUndecided
            resolve_options: dict[str, Any] = {}
            if (
                returning
                or queued.source == "goal_followup"
                or (command is not None and command.restricted)
            ):
                resolve_options["include_subagents"] = False
            if gate is not None and gate.surface == "room_text":
                resolve_options["room_text_policy"] = gate
            if (routed := await routed_model_id(db, run.id)) is not None:
                resolve_options["routed_model_id"] = routed
            left_out = await resume_left_out(db, run.id) if queued.source == "resume" else None
            if (
                command is not None
                and command.source == "resume"
                and command.parent is not None
                and source != ROOM_SOURCE
            ):
                resolve_options["run_path"] = await origin_run_path(db, command.parent)
            with connections_strict(left_out):
                resolved: AgentConfig = await facade_attr("resolve_agent_context")(
                    db,
                    queued.conversation_id,
                    current_user,
                    context=context,
                    checkpoint_id=queued.checkpoint_id,
                    contract_chat=run.execution_contract_version == 1,
                    **resolve_options,
                )
            cfg = resolved
            if queued.source == "team_message" or "team_question_start" in (run_metadata or {}):
                from app.team.activation import valid_input
                from app.team.offers import background_replies

                if not await valid_input(db, context, queued) or not await background_replies(cfg):
                    raise GateRejected(GateReason.INVALID_ADMISSION)
            if gate is not None:
                if resolved.runtime_profile != "standard" or resolved.run_path != "chat":
                    raise GateRejected(GateReason.INVALID_ADMISSION)
                cfg.conversation_gate = gate
            if command is not None:
                conversation = await require_private_conversation(
                    db, queued.conversation_id, context
                )
                prepared = await commands.prepare_command(
                    db, command, conversation=conversation, context=context, cfg=resolved
                )
                input_payload, config_transform = (
                    prepared.input_payload,
                    prepared.config_transform,
                )
                if (
                    command.source == "resume"
                    and run.execution_contract_version == 1
                    and command.parent is not None
                    and resolved.room_execution is None
                ):
                    admitted_parent = command.parent.id
                if config_transform is not None:
                    cfg = config_transform(resolved)
        except RoomBudgetExceeded as exc:
            error_code = run_error_code(exc, "queue_rehydrate_failed")
        except GateRejected as exc:
            if _defer_room_start(exc, source, expected_run_id):
                return None
            error_code = exc.code
        except (AppError, HTTPException, ValueError) as exc:
            if _defer_room_start(exc, source, expected_run_id):
                return None
            logger.warning(
                "queued input rehydration failed input_id=%s", input_id, exc_info=not protected
            )
            needed = requirements.connection_error(exc) if not protected else None
            if isinstance(exc, commands.CommandUnavailable):
                error_code = "run_command_unavailable"
            elif needed is not None:
                error_code, connection = needed.code, requirements.requirements_of(needed)
            elif isinstance(exc, AppError) and exc.code in {
                "independent_job_unsupported",
                "queue_branch_unpinned",
            }:
                error_code = exc.code
            else:
                error_code = "queue_rehydrate_failed"
        if error_code is None and command is None:
            try:
                input_payload = await reauthorize_resource_context_payload(
                    db,
                    ResourceContextScope(
                        context=context,
                        agent_id=queued.agent_id,
                        conversation_id=queued.conversation_id,
                    ),
                    input_payload,
                    reference_pin=(run_metadata or {}).get("moldy_turn_references")
                    if queued.source == "chat"
                    else None,
                )
            except AppError as exc:
                if exc.status not in (403, 404, 409):
                    raise
                error_code = "queue_resource_context_unavailable"
            except HTTPException:
                logger.warning(
                    "queued resource context unavailable input_id=%s",
                    input_id,
                    exc_info=not protected,
                )
                error_code = "queue_resource_context_unavailable"
        if error_code is None and (choice_id := (run_metadata or {}).get("moldy_selection_input")):
            from app.services.moldy_selections import selected as checked_choices

            try:
                if not await checked_choices(
                    db, context, queued.conversation_id, uuid.UUID(choice_id)
                ):
                    error_code = "queue_resource_context_unavailable"
            except AppError:
                error_code = "queue_resource_context_unavailable"
        if (
            error_code is None
            and queued.source == "chat"
            and "moldy_platform_read" in (run_metadata or {})
        ):
            from app.schemas.moldy import MainContext
            from app.services.moldy_context import resolve_main_target

            try:
                main = MainContext.model_validate((run_metadata or {}).get("moldy_platform_read"))
                await resolve_main_target(db, context, queued.conversation_id, main)
            except AppError as exc:
                if exc.status not in (403, 404, 409):
                    raise
                error_code = "authority_revoked"
            except ValueError:
                error_code = "queue_rehydrate_failed"
        if error_code is None and returning:
            try:
                _, current = await moldy_results.verify(db, context, queued)
                if current.version != policy.version:
                    raise GateRejected(GateReason.INVALID_ADMISSION)
            except GateRejected as exc:
                error_code = exc.code
        attachment_ids = (
            [uuid.UUID(value) for value in queued.attachment_ids] if error_code is None else []
        )
        conversation_id = queued.conversation_id
        run_id = run.id
        peer_turn = (
            isinstance(context, RoomExecutionContext)
            and source == ROOM_SOURCE
            and queued.source in (ROOM_PEER_QUESTION, ROOM_HANDOFF)
        )
        agent_input = queued.source in AGENT_SOURCES or queued.source == "team_message"
        source = (
            "chat"
            if peer_turn or queued.source in {"steer", "goal_followup"} or agent_input
            else queued.source
        )
        executor = "resume_agent_stream" if queued.source == "resume" else "execute_agent_stream"
        if agent_input and error_code is None:
            [message] = input_payload["messages"]
            input_payload = {
                **input_payload,
                "messages": [
                    {
                        **message,
                        "id": message.get("id") or str(queued.id),
                        "response_metadata": {INBOX_INPUT_MARKER: True},
                    }
                ],
            }
        if legacy and command is None and error_code is None:
            input_payload = input_payload.get("messages")
        elif not legacy:
            executor += "_langgraph"

    if error_code is not None or cfg is None:
        await _fail_claimed_input(
            input_id,
            error_code=error_code or "queue_rehydrate_failed",
            expected_run_id=run_id,
            connection=connection,
            org_context=context,
        )
        return None if error_code in ROOM_BUDGET_RUN_CODES else run

    local_task = registry.get(run_id)
    if local_task is not None and not local_task.done():
        return run
    try:
        with (
            admitted_resume(run_id, cfg, input_payload, parent=admitted_parent)
            if admitted_parent is not None and source == "resume"
            else nullcontext()
        ):
            await facade_attr("start_conversation_run")(
                run_id=run_id,
                conversation_id=conversation_id,
                cfg=cfg,
                user=current_user,
                input_payload=input_payload,
                moldy_source=source,
                executor_fn=facade_attr(executor),
                registry=registry,
                attachment_ids=attachment_ids,
                **({"config_transform": config_transform} if config_transform else {}),
            )
    except RunTaskAlreadyRegisteredError:
        local_task = registry.get(run_id)
        if local_task is None or local_task.done():
            raise
    except RoomBudgetExceeded as exc:
        await _fail_claimed_input(
            input_id,
            error_code=run_error_code(exc, "queue_rehydrate_failed"),
            expected_run_id=run_id,
        )
        return None
    except AppError as exc:
        if _defer_room_start(exc, identity.conversation_source, expected_run_id):
            return None
        if identity.conversation_source != ROOM_SOURCE or exc.status not in {403, 404}:
            raise
        await _fail_claimed_input(input_id, error_code="authority_revoked", expected_run_id=run_id)
    return run


async def _fail_claimed_input(
    input_id: uuid.UUID,
    *,
    error_code: str,
    expected_run_id: uuid.UUID | None = None,
    connection: Sequence[Mapping[str, Any]] = (),
    org_context: OrgContext | None = None,
) -> None:
    """Fail the claimed input and its queued run, keeping ``connection`` for the card (1-5).

    With the launch's ``org_context`` the same transaction can also open the ``retry``
    wait the server continues once connected (2-3); its owners hear after the commit (2-6).
    """
    scope = await facade_attr("_input_company")(input_id)
    if scope is None:
        return
    async with facade_attr("_company_session")(scope) as db:
        identity = await metadata.load_queue_input_identity(db, input_id)
        if (
            identity is None
            or identity.run_id is None
            or identity.status != "claimed"
            or (expected_run_id is not None and expected_run_id != identity.run_id)
        ):
            return
        conversation = (
            await db.execute(
                select(Conversation.id, Conversation.user_id, Conversation.agent_id)
                .where(Conversation.id == identity.conversation_id)
                .with_for_update(of=Conversation)
            )
        ).one_or_none()
        run = await db.scalar(
            select(ConversationRun)
            .where(ConversationRun.id == identity.run_id)
            .with_for_update(of=ConversationRun)
            .options(*metadata.RUN_TERMINAL_OPTIONS)
        )
        if conversation is None or run is None or run.status != "queued":
            return
        queued = await db.scalar(
            select(ConversationRunInput)
            .where(ConversationRunInput.id == input_id)
            .with_for_update(of=ConversationRunInput)
            .options(metadata.INPUT_TERMINAL_OPTIONS)
        )
        if queued is None or queued.run_id != run.id or queued.status != "claimed":
            return
        queued.status = "failed"
        queued.revision += 1
        if not metadata.queue_binding_matches(queued, run, conversation):
            await db.commit()
            return
        await conversation_run_service.transition_run(
            db,
            run,
            "failed",
            error_code=error_code,
            error_message="Queued input could not be reconstructed.",
            pending_connection=bool(org_context and connection),
        )
        await store_connection(db, run.id, connection)
        wait_id = None
        if org_context is not None and connection:
            from app.services.tool_connection_wait_open import open_retry_wait

            wait_id = await open_retry_wait(
                db,
                context=org_context,
                conversation_source=identity.conversation_source,
                conversation_id=identity.conversation_id,
                agent_id=queued.agent_id,
                input_id=queued.id,
                run_id=run.id,
                items=connection,
            )
            if not wait_id and run.execution_contract_version:
                from app.services.execution_contract.admission import transition

                await transition(db, run)
        context = None
        if (
            identity.conversation_source != ROOM_SOURCE
            and run.source == "resume"
            and run.org_id is not None
            and run.tenant_id is not None
        ):
            context = OrgContext(org_id=run.org_id, tenant_id=run.tenant_id, user_id=run.user_id)
        await db.commit()
        if wait_id is not None:
            from app.services.tool_connection_waits import notify_wait_owners

            await notify_wait_owners(db, wait_id)

    if context is not None:
        from app.approvals.waiters import settle_best_effort

        await settle_best_effort(identity.run_id, "failed", context)
