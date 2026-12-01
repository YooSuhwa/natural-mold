from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.dependencies import (
    CurrentUser,
    OwnedConversation,
    get_current_user,
    get_db,
    get_org_context,
    verify_csrf,
)
from app.schemas.conversation import MessagesEnvelope, SwitchBranchRequest
from app.schemas.conversation_scope import ConversationBranchMutation
from app.services import chat_service
from app.services.chat.transcript import read_transcript
from app.services.conversation_audit_service import record_conversation_audit

router = APIRouter(tags=["conversations"])


@router.get(
    "/api/conversations/{conversation_id}/messages",
    response_model=MessagesEnvelope,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_messages(
    conversation_id: uuid.UUID,
    conv: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    view: Literal["owner", "export"] = "owner",
):
    return await read_transcript(
        db, conversation_id=conversation_id, context=context, conv=conv, user_id=user.id, view=view
    )


@router.post(
    "/api/conversations/{conversation_id}/messages/switch-branch",
    status_code=204,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def switch_branch(
    conversation_id: uuid.UUID,
    data: SwitchBranchRequest,
    request: Request,
    conv: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: OrgContext = Depends(get_org_context),
) -> None:
    await chat_service.require_executable_conversation(db, conversation_id, context)
    from app.services.thread_branch_service import checkpoint_exists

    if not await checkpoint_exists(
        await conversation_checkpointer(str(conversation_id), context, db=db),
        str(conversation_id),
        data.checkpoint_id,
    ):
        raise HTTPException(
            status_code=422,
            detail="checkpoint does not belong to this conversation.",
        )

    await chat_service.set_active_branch(
        db, ConversationBranchMutation(conversation_id, context, data.checkpoint_id)
    )
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.switch_branch",
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conv),
        title=conv.title,
        metadata={"checkpoint_id": data.checkpoint_id},
    )
    await db.commit()
