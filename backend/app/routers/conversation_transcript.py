from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.conversation_scope import require_conversation_agent_id, require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.conversation_gate.snapshot import protect_transcript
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
from app.services.ag_ui_history_input_ids import verified_transcript_input_ids
from app.services.ag_ui_read_access import require_read_conversation
from app.services.ag_ui_read_target import conversation_output_policy
from app.services.ag_ui_snapshot import require_snapshot_policy
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.chat.transcript import read_transcript
from app.services.conversation_audit_service import record_conversation_audit

router = APIRouter(tags=["conversations"])


@router.get(
    "/api/conversations/{conversation_id}/messages",
    response_model=MessagesEnvelope,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_messages(
    request: Request,
    response: Response,
    conversation_id: uuid.UUID,
    conv: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    view: Literal["owner", "export"] = "owner",
) -> MessagesEnvelope:
    selected = conv.active_branch_checkpoint_id
    policy = await conversation_output_policy(db, conv, context)
    history = await read_transcript(
        db, conversation_id=conversation_id, context=context, conv=conv, user_id=user.id, view=view
    )
    if conv.source not in {"ui", "draft"}:
        return history
    response.headers["Cache-Control"] = "no-store"
    version = None
    if policy is not None and policy.mode != "off":
        verified_ids = {str(conv.id)}
        if conv.agent_id is not None:
            verified_ids.add(str(conv.agent_id))
        for run in (history.active_run, history.latest_run):
            if run is not None:
                verified_ids.update(
                    str(item) for item in (run.id, run.agent_id, run.parent_run_id) if item
                )
        verified_checkpoints = (
            {history.active_checkpoint_id} if history.active_checkpoint_id else set()
        )
        for row in history.messages:
            if row.branch_checkpoint_id:
                verified_checkpoints.add(row.branch_checkpoint_id)
            verified_checkpoints.update(row.sibling_checkpoint_ids)
        history = await protect_transcript(
            history,
            policy,
            verified_server_ids=verified_ids,
            verified_checkpoint_ids=verified_checkpoints,
            secret_values=await collect_conversation_secret_values(db, conv, context),
            verified_input_ids=await verified_transcript_input_ids(
                db, conv.id, context, history.messages
            ),
        )
        version = policy.version
        current = await require_read_conversation(
            db, request=request, context=context, conversation_id=conversation_id
        )
    else:
        current = await require_private_conversation(db, conversation_id, context)
    await require_snapshot_policy(
        db, current, context, version=version, selected_checkpoint=selected
    )
    return history


@router.post(
    "/api/conversations/{conversation_id}/messages/switch-branch",
    status_code=204,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def switch_branch(
    conversation_id: uuid.UUID,
    data: SwitchBranchRequest,
    request: Request,
    _csrf: Annotated[None, Depends(verify_csrf)],
    conv: OwnedConversation,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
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
