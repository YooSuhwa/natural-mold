from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import request_authz_service, require_agent_run
from app.authz.conversation_scope import load_private_conversation, require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.conversation_refs import ConversationRef, conversation_ref
from app.schemas.conversation_run_input import (
    ConversationRunInputEditRequest,
    ConversationRunInputListResponse,
    ConversationRunInputPromoteRequest,
    ConversationRunInputReorderRequest,
    ConversationRunInputResponse,
)
from app.services import conversation_run_queue_service
from app.services.conversation_gate_queue_display import visible_queue_inputs
from app.services.conversation_run_queue_promotion import apply_pending_input, promote_pending_input
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.services.message_origins import Origin
from app.team.history import Choice, TeamDecisionResult, TeamHistory

router = APIRouter(tags=["conversation-run-inputs"])


async def _visible_input(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    item: ConversationRunInput,
) -> ConversationRunInputResponse:
    rows = await visible_queue_inputs(db, context, conversation_id, [item])
    if not rows:
        raise conversation_run_queue_service.queue_input_not_found()
    return rows[0]


async def _owned_conversation(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> ConversationRef:
    conversation = await load_private_conversation(db, conversation_id, context)
    if conversation is None:
        raise conversation_run_queue_service.queue_input_not_found()
    return conversation_ref(conversation)


async def _executable_conversation(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> ConversationRef:
    agent_id = await conversation_run_queue_service.require_queue_executable(
        db, conversation_id, context
    )
    conversation = await load_private_conversation(db, conversation_id, context)
    if conversation is None or conversation.agent_id != agent_id:
        raise conversation_run_queue_service.queue_input_not_found()
    return conversation_ref(conversation)


@router.get(
    "/api/conversations/{conversation_id}/run-inputs",
    response_model=ConversationRunInputListResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_conversation_run_inputs(
    conversation_id: uuid.UUID,
    response: Response,
    input_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> ConversationRunInputListResponse:
    response.headers["Cache-Control"] = "no-store"
    conversation = await require_private_conversation(db, conversation_id, context)
    items = await conversation_run_queue_service.list_inputs(
        db,
        conversation_id=conversation_id,
        context=context,
        input_id=input_id,
    )
    return ConversationRunInputListResponse(
        queue_paused=conversation.queue_paused,
        items=await visible_queue_inputs(db, context, conversation_id, items),
    )


@router.patch(
    "/api/conversations/{conversation_id}/run-inputs/{input_id}",
    response_model=ConversationRunInputResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def edit_conversation_run_input(
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    payload: ConversationRunInputEditRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> ConversationRunInputResponse:
    item = await conversation_run_queue_service.edit_pending_input(
        db,
        conversation_id=conversation_id,
        input_id=input_id,
        context=context,
        expected_revision=payload.expected_revision,
        input_payload=payload.input,
        action_id=payload.action_id,
    )
    await db.commit()
    return await _visible_input(db, context, conversation_id, item)


@router.delete(
    "/api/conversations/{conversation_id}/run-inputs/{input_id}",
    response_model=ConversationRunInputResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def delete_conversation_run_input(
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    expected_revision: int = Query(ge=1),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> ConversationRunInputResponse:
    await _executable_conversation(db, conversation_id, context)
    item = await conversation_run_queue_service.delete_pending_input(
        db,
        conversation_id=conversation_id,
        input_id=input_id,
        context=context,
        expected_revision=expected_revision,
    )
    await db.commit()
    return await _visible_input(db, context, conversation_id, item)


@router.post(
    "/api/conversations/{conversation_id}/run-inputs/{input_id}/promote",
    response_model=ConversationRunInputResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def promote_conversation_run_input(
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    payload: ConversationRunInputPromoteRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _authz: AuthzService = Depends(request_authz_service),
) -> ConversationRunInputResponse:
    confirmed = "expected_predecessor_run_id" in payload.model_fields_set
    if confirmed and ("target_run_id" in payload.model_fields_set or payload.action_id is None):
        raise HTTPException(422, "Invalid promotion target")
    if payload.action_id is not None and not confirmed and payload.target_run_id is None:
        raise HTTPException(422, "Missing promotion target")
    if payload.action_id is None:
        await _executable_conversation(db, conversation_id, context)
    if payload.target_run_id is not None:
        item = await apply_pending_input(
            db,
            conversation_id=conversation_id,
            input_id=input_id,
            context=context,
            expected_revision=payload.expected_revision,
            run_id=payload.target_run_id,
            action_id=payload.action_id,
        )
        await db.commit()
        return await _visible_input(db, context, conversation_id, item)
    promoted = await promote_pending_input(
        db,
        conversation_id=conversation_id,
        input_id=input_id,
        context=context,
        expected_revision=payload.expected_revision,
        action_id=payload.action_id,
        expected_predecessor_run_id=payload.expected_predecessor_run_id,
    )
    await db.commit()
    if promoted.replayed:
        return await _visible_input(db, context, conversation_id, promoted.input)
    if promoted.predecessor_run_id is not None:
        from app.services.conversation_run_worker import get_run_task_registry

        get_run_task_registry().request_cancel(promoted.predecessor_run_id, reason="steer")
    else:
        await dispatch_next_for_conversation(conversation_id)
    await db.refresh(promoted.input)
    return await _visible_input(db, context, conversation_id, promoted.input)


@router.post(
    "/api/conversations/{conversation_id}/run-inputs/reorder",
    response_model=list[ConversationRunInputResponse],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def reorder_conversation_run_inputs(
    conversation_id: uuid.UUID,
    payload: ConversationRunInputReorderRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> list[ConversationRunInputResponse]:
    await _executable_conversation(db, conversation_id, context)
    items = await conversation_run_queue_service.reorder_pending_inputs(
        db,
        conversation_id=conversation_id,
        context=context,
        ordered_input_ids=payload.ordered_input_ids,
        expected_revisions=payload.expected_revisions,
    )
    await db.commit()
    return await visible_queue_inputs(db, context, conversation_id, items)


@router.post(
    "/api/conversations/{conversation_id}/run-inputs/resume",
    response_model=ConversationRunInputListResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def resume_conversation_run_inputs(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(request_authz_service),
) -> ConversationRunInputListResponse:
    executable = await _executable_conversation(db, conversation_id, context)
    await require_agent_run(context, executable.agent_id, authz=authz)
    await conversation_run_queue_service.resume_queue(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    await db.commit()
    await dispatch_next_for_conversation(conversation_id)
    conversation = await _owned_conversation(db, conversation_id, context)
    items = await conversation_run_queue_service.list_inputs(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    return ConversationRunInputListResponse(
        queue_paused=conversation.queue_paused,
        items=await visible_queue_inputs(db, context, conversation_id, items),
    )


@router.get(
    "/api/conversations/{conversation_id}/message-origins", response_model=dict[str, Origin]
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_message_origins(
    conversation_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    from app.services.message_origins import message_origins

    response.headers["Cache-Control"] = "private, no-store"
    conversation = await require_private_conversation(db, conversation_id, context)
    return await message_origins(db, conversation, context)


@router.get("/api/conversations/{conversation_id}/team-messages", response_model=TeamHistory)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def team_messages(
    conversation_id: uuid.UUID,
    response: Response,
    before: uuid.UUID | None = None,
    after: str | None = Query(default=None, max_length=128),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    from app.services.execution_contract.identity import ContractError
    from app.team.history import history

    response.headers["Cache-Control"] = "private, no-store"
    conv = await require_private_conversation(db, conversation_id, context)
    try:
        return await history(db, context, conv, before, after=after)
    except ContractError:
        raise HTTPException(404, "협업 내역을 찾을 수 없어요.") from None


@router.post(
    "/api/conversations/{conversation_id}/team-messages/{team_id}/{question_id}/decision",
    response_model=TeamDecisionResult,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def decide_team_message(
    conversation_id: uuid.UUID,
    team_id: uuid.UUID,
    question_id: uuid.UUID,
    choice: Choice,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    from app.services.execution_contract.identity import ContractError
    from app.team.history import decide

    await require_private_conversation(db, conversation_id, context)
    try:
        wake = await decide(db, context, conversation_id, team_id, question_id, choice)
        await db.commit()
        if wake:
            from app.team.wakeup import try_queue

            await try_queue(db, context, wake)
    except (ContractError, ValueError):
        raise HTTPException(
            409, "질문 상태가 바뀌었어요. 새로고침 후 다시 확인해 주세요."
        ) from None
    return {"accepted": True}
