"""Accept and recover an owned edit or regeneration from an immutable checkpoint."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException, Request
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Overwrite
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import FORK_APPEND_COUNT
from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.org_context import OrgContext
from app.conversation_gate.ingress import inspect_public_run_id, inspect_with_observations
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.web_content import checked_references
from app.dependencies import CurrentUser
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import JsonValue
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY, is_omitted_user_message
from app.schemas.moldy import MainContext
from app.services import moldy_access_run
from app.services.ag_ui_commands import (
    PROJECTION_VERSION,
    AgUiRunBinding,
    CommandAdmission,
    bind_command,
)
from app.services.ag_ui_fork_branch import FORK_SELECTION_KEY
from app.services.ag_ui_fork_checkpoints import (
    ForkOperation,
    ForkOrigin,
    load_fork_checkpoint,
    regeneration_reference,
)
from app.services.agent_execution_owner import OwnedExecutionRequest, admit_chat_execution
from app.services.chat_resource_context_integration import (
    freeze_resource_context_payload,
    reauthorize_resource_context_payload,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_continuation_gate import protected_fork_producers
from app.team.context import can_read_thread
from app.team.withdrawn import marks


def _input_kwargs(message: dict[str, JsonValue]) -> dict[str, bool]:
    if "additional_kwargs" not in message:
        return {}
    if is_omitted_user_message(message):
        return {OMITTED_MEDIA_KEY: True}
    raise HTTPException(status_code=422, detail="Invalid fork message metadata")


def _user_delta(input_payload: dict[str, JsonValue], operation: ForkOperation) -> str | None:
    messages = input_payload.get("messages")
    if operation == "regenerate" and (messages is None or messages == []):
        return None
    if operation == "edit" and isinstance(messages, list) and len(messages) == 1:
        message = messages[0]
        if (
            isinstance(message, dict)
            and message.get("role") == "user"
            and set(message) <= {"id", "role", "content", "additional_kwargs"}
            and isinstance(message.get("id"), str)
            and isinstance(content := message.get("content"), str)
        ):
            _input_kwargs(message)
            return content
    raise HTTPException(status_code=422, detail="Invalid fork input")


async def accept_fork(
    *,
    db: AsyncSession,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    request: Request,
    cfg: AgentConfig,
    admission: CommandAdmission,
    operation: ForkOperation,
    checkpoint_id: str,
    expected_head: str | None,
    input_payload: dict[str, JsonValue],
    attachment_ids: list[uuid.UUID],
    policy: GatePolicy | None = None,
    main: MainContext | None = None,
    access: moldy_access_run.Admission | None = None,
) -> AgUiRunBinding:
    from app.services.ag_ui_deferred_delivery import seal_ag_ui_delivery
    from app.services.ag_ui_start_effects import apply_start_effects, authorize_start_attachments

    agent_id = require_conversation_agent_id(conversation)
    protected_producers = (
        await protected_fork_producers(db, conversation, context, cfg.runtime_profile)
        if policy is None
        else frozenset()
    )
    preview = _user_delta(input_payload, operation)
    if policy is not None:
        await inspect_public_run_id(policy, admission.public_run_id)
        if preview is not None:
            messages = input_payload["messages"]
            if not isinstance(messages, list) or not isinstance(messages[0], dict):
                raise HTTPException(422, "Invalid edit")
            source = messages[0].get("id")
            preview, _ = await inspect_with_observations(
                policy, preview, source_id=source if isinstance(source, str) else None
            )
            input_payload = {**input_payload, "messages": [{**messages[0], "content": preview}]}
    if operation == "regenerate" and (attachment_ids or "resource_context" in input_payload):
        raise HTTPException(status_code=422, detail="Regeneration accepts no new input")
    await authorize_start_attachments(db, context, conversation.id, attachment_ids)
    saver = await conversation_checkpointer(str(conversation.id), context, db=db, goes_on=True)
    origin = ForkOrigin() if main else None
    head, _ = await load_fork_checkpoint(
        saver,
        thread_id=str(conversation.id),
        tenant_id=context.tenant_id,
        selected=conversation.active_branch_checkpoint_id,
        target=checkpoint_id,
        expected=expected_head,
        operation=operation,
        protected_producers=protected_producers,
        origin=origin,
    )
    frozen = await freeze_resource_context_payload(
        db, ResourceContextScope(context, agent_id, conversation.id), input_payload
    )
    metadata: dict[str, JsonValue] = {"ag_ui_projection_version": PROJECTION_VERSION}
    if policy is not None:
        from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY
        from app.services.chat_resource_context_payload import frozen_resource_context_from_payload

        if references := frozen_resource_context_from_payload(frozen):
            frozen[INTERNAL_RESOURCE_CONTEXT_KEY] = await checked_references(policy, references)
        metadata[ADMISSION_METADATA_KEY] = policy.to_snapshot()
    if origin is not None and main:
        from app.services.moldy_context import stale_context
        from app.services.moldy_forks import inherited_choice, producer_run
        from app.services.returned_turns import withdrawn_result_runs

        choice = await inherited_choice(db, context, conversation, main, origin.producer, preview)
        if access is None or not origin.producer:
            raise stale_context()
        source = await producer_run(db, context, conversation, uuid.UUID(origin.producer))
        if operation == "regenerate" and source.id in await withdrawn_result_runs(
            db, context, conversation.id
        ):
            raise stale_context()
        metadata[moldy_access_run.KEY] = access.branch(
            source, attachments=bool(attachment_ids)
        ).model_dump(mode="json")
        metadata["moldy_fork_main"] = main.model_dump(mode="json")
        if choice:
            metadata["moldy_fork_input"] = str(choice.input_id)
            metadata["moldy_fork_origin"] = choice.origin.model_dump(mode="json")
            if question := _asked_message(input_payload, source):
                metadata["moldy_fork_question"] = question
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation.id,
            root_agent_id=agent_id,
            context=context,
            source="chat",
            run_source=operation,
            run_metadata=metadata,
            input_preview=preview,
        ),
    )
    private: dict[str, JsonValue] = {
        "expected_head": head,
        "input": frozen,
        "attachment_ids": [str(value) for value in attachment_ids],
    }
    encrypted = await seal_ag_ui_delivery(
        db,
        context=context,
        conversation_id=conversation.id,
        public_run_id=admission.public_run_id,
        run_id=accepted.run_id,
        source=operation,
        parent_run_id=None,
        checkpoint_id=checkpoint_id,
        payload=private,
        policy=policy,
    )
    binding = await bind_command(
        db,
        admission,
        run_id=accepted.run_id,
        checkpoint_id=checkpoint_id,
        delivery_encrypted=encrypted,
    )
    await apply_start_effects(
        db,
        context=context,
        user=user,
        conversation=conversation,
        request=request,
        cfg=cfg,
        run_id=accepted.run_id,
        message_preview=preview,
        attachment_ids=attachment_ids,
        source="ag_ui",
    )
    return binding


def _asked_message(input_payload: dict[str, JsonValue], producer: ConversationRun) -> JsonValue:
    """The message that asks the inherited choice: an edit sends it under a new id."""
    messages = input_payload.get("messages")
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        return messages[0].get("id")
    return (producer.metadata_json or {}).get("moldy_fork_question")


async def prepare_fork_delivery(
    db: AsyncSession,
    *,
    run: ConversationRun,
    conversation: Conversation,
    context: OrgContext,
    user: CurrentUser,
    cfg: AgentConfig,
    checkpoint_id: str,
    payload: JsonValue,
) -> tuple[dict[str, Any], list[uuid.UUID], AIMessage | None]:
    from app.services.ag_ui_start_effects import authorize_start_attachments

    source = run.source
    actor = (context.user_id, context.org_id, context.tenant_id)
    if (
        source not in {"edit", "regenerate"}
        or not checkpoint_id
        or cfg.checkpoint_id != checkpoint_id
        or run.conversation_id != conversation.id
        or cfg.thread_id != str(conversation.id)
        or cfg.org_context != context
        or run.parent_run_id is not None
        or run.status != "queued"
        or not run.is_active
        or run.cancel_requested_at is not None
        or run.agent_id != conversation.agent_id
        or (conversation.user_id, conversation.org_id, conversation.tenant_id) != actor
        or (run.user_id, run.org_id, run.tenant_id) != actor
        or user.id != context.user_id
        or not isinstance(payload, dict)
    ):
        raise ValueError("Invalid fork delivery scope")
    operation: ForkOperation = "edit" if source == "edit" else "regenerate"
    head = payload.get("expected_head")
    input_payload = payload.get("input")
    file_ids = payload.get("attachment_ids")
    if (
        not isinstance(head, str)
        or not head
        or not isinstance(input_payload, dict)
        or not isinstance(file_ids, list)
        or not all(isinstance(value, str) for value in file_ids)
    ):
        raise ValueError("Invalid stored fork input")
    _user_delta(input_payload, operation)
    attachment_ids = [uuid.UUID(value) for value in file_ids if isinstance(value, str)]
    await authorize_start_attachments(
        db, context, conversation.id, attachment_ids, require_linked=True
    )
    scope = ResourceContextScope(
        context, require_conversation_agent_id(conversation), conversation.id
    )
    runtime = await reauthorize_resource_context_payload(db, scope, input_payload)
    append: list[HumanMessage] = []
    messages = runtime.get("messages", [])
    if not isinstance(messages, list):
        raise ValueError("Invalid stored fork delta")
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            raise ValueError("Invalid stored fork role")
        content = message.get("content")
        mid = message.get("id")
        if not isinstance(content, str) or (mid is not None and not isinstance(mid, str)):
            raise ValueError("Invalid stored fork message")
        append.append(
            HumanMessage(content=content, id=mid, additional_kwargs=_input_kwargs(message))
        )
    saver = await conversation_checkpointer(str(conversation.id), context, db=db, goes_on=True)
    choice = (run.metadata_json or {}).get("moldy_fork_input")
    origin = ForkOrigin() if choice else None
    head, history = await load_fork_checkpoint(
        saver,
        thread_id=str(conversation.id),
        tenant_id=context.tenant_id,
        selected=conversation.active_branch_checkpoint_id,
        target=checkpoint_id,
        expected=head,
        operation=operation,
        origin=origin,
    )
    if origin:
        from app.services.moldy_context import stale_context
        from app.services.moldy_forks import inherited_choice

        main = MainContext.model_validate((run.metadata_json or {}).get("moldy_platform_read"))
        found = await inherited_choice(
            db, context, conversation, main, origin.producer, _user_delta(input_payload, operation)
        )
        if (
            not found
            or str(found.input_id) != choice
            or found.origin.model_dump(mode="json")
            != (run.metadata_json or {}).get("moldy_fork_origin")
            or choice != (run.metadata_json or {}).get("moldy_selection_input")
        ):
            raise stale_context()
    previous_answer = None
    if operation == "regenerate":
        withdrawn = await marks(db, context, conversation.id)
        items = frozenset(uuid.UUID(item) for mark in withdrawn for item in mark.items)
        if await can_read_thread(db, context, conversation.id, without=items):
            previous_answer = await regeneration_reference(
                saver,
                thread_id=str(conversation.id),
                tenant_id=context.tenant_id,
                verified_head=head,
                history=history,
                withdrawn=withdrawn,
            )
    policy = admission_policy_for_run(run.metadata_json, context.tenant_id)
    if policy is not None:
        from app.conversation_gate.history_ids import saved_history_scope
        from app.conversation_gate.history_messages import keep_steer_position, safe_history_message
        from app.conversation_gate.policy import saved_content_policy

        saved = saved_content_policy(policy)

        with saved_history_scope():
            checked_history = [
                await safe_history_message(saved, message, direction="ingress")
                for message in history
            ]
            for message, checked in zip(history, checked_history, strict=True):
                await keep_steer_position(saved, message, checked)
            history = checked_history
        if previous_answer is not None:
            checked_answer = await safe_history_message(saved, previous_answer, direction="ingress")
            previous_answer = checked_answer if isinstance(checked_answer, AIMessage) else None
    run.metadata_json = {
        **(run.metadata_json or {}),
        FORK_SELECTION_KEY: conversation.active_branch_checkpoint_id,
    }
    return (
        {
            **runtime,
            "messages": Overwrite(value=[*history, *append]),
            FORK_APPEND_COUNT: len(append),
        },
        attachment_ids,
        previous_answer,
    )
