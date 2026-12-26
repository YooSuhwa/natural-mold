from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import can_read_conversation_run_id, require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.conversation_gate.metadata import visible_run_metadata
from app.dependencies import (
    CurrentUser,
    OwnedConversation,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
    verify_csrf,
)
from app.error_codes import resume_not_found
from app.routers.conversation_run_cancel import cancel_owned_conversation_run
from app.schemas.conversation_run import ConversationRunHistoryResponse, ConversationRunResponse
from app.services import conversation_run_service

router = APIRouter(tags=["conversations"])


@router.get(
    "/api/conversations/{conversation_id}/runs/active",
    response_model=ConversationRunHistoryResponse | None,
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_active_conversation_run(
    response: Response,
    conversation_id: uuid.UUID,
    conversation: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    run = await conversation_run_service.get_active_run(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if run is None or not await can_read_conversation_run_id(db, conversation, run.id, context):
        return None
    history = ConversationRunHistoryResponse.model_validate(run)
    history.model_name = await conversation_run_service.used_chat_model(db, run, conversation)
    return await visible_run_metadata(db, conversation, context, history)


@router.post(
    "/api/conversations/{conversation_id}/runs/{run_id}/cancel",
    response_model=ConversationRunResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def cancel_conversation_run(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    cancel_independent_jobs: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    result = await cancel_owned_conversation_run(
        db=db,
        conversation_id=conversation_id,
        run_id=run_id,
        user=user,
        context=context,
        request=request,
        cancel_independent_jobs=cancel_independent_jobs,
    )
    conversation = await require_private_conversation(db, conversation_id, context)
    return await visible_run_metadata(
        db, conversation, context, ConversationRunResponse.model_validate(result.run)
    )


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}",
    response_model=ConversationRunHistoryResponse,
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_run(
    response: Response,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    conversation: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    response.headers["Cache-Control"] = "private, no-store"
    if not await can_read_conversation_run_id(db, conversation, run_id, context):
        raise resume_not_found()
    run = await conversation_run_service.get_run_for_user(
        db,
        conversation_id=conversation_id,
        run_id=run_id,
        context=context,
    )
    if run is None:
        raise resume_not_found()
    history = ConversationRunHistoryResponse.model_validate(run)
    history.model_name = await conversation_run_service.used_chat_model(db, run, conversation)
    return await visible_run_metadata(db, conversation, context, history)
