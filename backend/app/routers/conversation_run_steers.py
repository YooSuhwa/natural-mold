from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.dependencies import get_db, get_org_context, owned_conversation
from app.schemas.conversation_run_steer import (
    ConversationRunSteerResponse,
)
from app.services import conversation_run_steers

router = APIRouter(prefix="/api/conversations/{conversation_id}", tags=["conversation-run-steers"])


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
