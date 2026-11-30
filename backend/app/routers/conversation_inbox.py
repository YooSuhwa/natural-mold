from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.conversation_runs.inbox import list_inbox
from app.dependencies import get_db, get_org_context, owned_conversation
from app.schemas.conversation_inbox import ConversationInboxItem

router = APIRouter(prefix="/api/conversations/{conversation_id}", tags=["conversation-inbox"])


@router.get(
    "/inbox",
    response_model=list[ConversationInboxItem],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_conversation_inbox(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> list[ConversationInboxItem]:
    """Everything waiting in the conversation, whoever sent it, in the order it is taken."""
    items = await list_inbox(db, conversation_id, context)
    return [ConversationInboxItem.model_validate(item) for item in items]
