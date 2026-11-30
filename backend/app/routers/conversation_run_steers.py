from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.conversation_runs.inbox import UserSteer, post_to_inbox
from app.dependencies import get_db, get_org_context, owned_conversation, verify_csrf
from app.schemas.chat_resource_context import ChatResourceContextRequest
from app.schemas.conversation_run_steer import (
    ConversationRunSteerCreate,
    ConversationRunSteerResponse,
)
from app.services import conversation_run_steers

router = APIRouter(prefix="/api/conversations/{conversation_id}", tags=["conversation-run-steers"])


@router.post(
    "/runs/{run_id}/steers",
    response_model=ConversationRunSteerResponse,
    dependencies=[Depends(verify_csrf), Depends(owned_conversation), Depends(bind_request_authz)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def submit_run_steer(
    conversation_id: UUID,
    run_id: UUID,
    payload: ConversationRunSteerCreate,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> ConversationRunSteerResponse:
    resources = None
    if payload.resource_context:
        try:
            resources = ChatResourceContextRequest.model_validate(
                {"resources": payload.resource_context}
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="Invalid resource context") from exc
    posted = await post_to_inbox(
        db,
        UserSteer(
            conversation_id=conversation_id,
            run_id=run_id,
            context=context,
            client_request_id=payload.client_request_id,
            text=payload.text,
            queue_if_completed=payload.queue_if_completed,
            check_current_policy=True,
            attachment_ids=tuple(item.id for item in payload.attachments),
            resources=resources,
        ),
    )
    receipt = ConversationRunSteerResponse.model_validate(posted.given)
    await db.commit()
    if receipt.status == "queued" and payload.queue_if_completed:
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        await dispatch_next_for_conversation(conversation_id)
    return receipt


@router.get(
    "/runs/{run_id}/steers",
    response_model=list[ConversationRunSteerResponse],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_run_steers(
    conversation_id: UUID,
    run_id: UUID,
    before_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> list[ConversationRunSteerResponse]:
    rows = await conversation_run_steers.list_steers(
        db,
        conversation_id=conversation_id,
        context=context,
        run_id=run_id,
        before_sequence=before_sequence,
        limit=limit,
    )
    return [ConversationRunSteerResponse.model_validate(row) for row in rows]


@router.get(
    "/steers",
    response_model=list[ConversationRunSteerResponse],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_conversation_steers(
    conversation_id: UUID,
    before_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> list[ConversationRunSteerResponse]:
    rows = await conversation_run_steers.list_steers(
        db,
        conversation_id=conversation_id,
        context=context,
        before_sequence=before_sequence,
        limit=limit,
    )
    return [ConversationRunSteerResponse.model_validate(row) for row in rows]
