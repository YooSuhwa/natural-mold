"""Purpose-specific authority for private chat transcripts and execution."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.models.conversation import (
    AGENT_BUILDER_SOURCE,
    ASSISTANT_EDIT_SOURCE,
    WORKFLOW_EDIT_SOURCE,
    Conversation,
)


async def require_dedicated_chat_authority(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    authz: AuthzService | None = None,
) -> None:
    if conversation.source == AGENT_BUILDER_SOURCE:
        from app.services.builder_conversation import require_builder_conversation

        await require_builder_conversation(db, conversation, context, authz=authz)
    elif conversation.source == ASSISTANT_EDIT_SOURCE:
        from app.services.assistant_conversation import require_assistant_conversation

        await require_assistant_conversation(db, conversation, context, authz)
    elif conversation.source == WORKFLOW_EDIT_SOURCE:
        from app.services.workflow_editor_conversation import require_workflow_editor

        await require_workflow_editor(db, conversation, context)
