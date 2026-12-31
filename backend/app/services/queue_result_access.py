from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import current_run_fence
from app.conversation_runs.sources import (
    CONVERSATION_MESSAGE,
    CONVERSATION_REPLY,
    SUBAGENT_RESULT,
)
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.team.withdrawn import tainted_work

if TYPE_CHECKING:
    from app.conversation_runs.inbox import InboxItem
    from app.schemas.chat_resource_context import FrozenChatResourceContext

type ResultOrigins = dict[UUID, tuple[UUID | None, UUID | None] | UUID]
"""By item: the background job whose result it is and the chat of the job, or the other chat that
wrote it."""

_FROM_OTHER_CHATS = (CONVERSATION_REPLY, CONVERSATION_MESSAGE)


def result_origins(
    items: Iterable[ConversationRunInput | ConversationRunSteer | InboxItem],
) -> ResultOrigins:
    origins: ResultOrigins = {}
    for item in items:
        if item.source == SUBAGENT_RESULT:
            origins[item.id] = (item.sender_task_id, item.sender_conversation_id)
        elif item.source in _FROM_OTHER_CHATS and item.sender_conversation_id:
            origins[item.id] = item.sender_conversation_id
    return origins


async def hidden_results(
    db: AsyncSession, context: OrgContext, origins: ResultOrigins
) -> set[UUID]:
    if not origins:
        return set()
    results = {uid: origin for uid, origin in origins.items() if isinstance(origin, tuple)}
    jobs = {job for job, _ in results.values() if job is not None}
    readable = (
        await readable_job_conversations(db, context, job_ids=jobs, propagate_outage=True)
        if results
        else {}
    )
    fence = current_run_fence()
    hidden = {
        uid
        for uid, (job, child) in results.items()
        if not job or not child or readable.get(job) != child
    }
    return hidden | (await tainted_results(db, origins, fence.withdrawn) if fence else set())


async def tainted_results(
    db: AsyncSession, origins: ResultOrigins, withdrawn: Collection[UUID]
) -> set[UUID]:
    """Those that may rest on what the reader leaves out."""
    work = await tainted_work(db, withdrawn) if origins else set()
    return {
        uid
        for uid, origin in origins.items()
        if (origin[0] if isinstance(origin, tuple) else origin) in work
    }


async def unshown_results(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, origins: ResultOrigins
) -> set[UUID]:
    """``tainted_results`` for the screen of the chat, in a transaction of its own because the
    check of its team locks."""
    from app.services.returned_turns import may_hide, shown_turns

    if not origins or not await db.scalar(select(may_hide(conversation_id))):
        return set()
    await db.rollback()
    turns = await shown_turns(db, context, conversation_id)
    return await tainted_results(db, origins, turns.unshown)


async def queued_skills_readable(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    frozen: FrozenChatResourceContext,
) -> bool:
    from app.authz.conversation_scope import require_private_conversation
    from app.exceptions import AppError
    from app.schemas.chat_resource_context import FrozenChatResourceContext
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_errors import (
        ResourceContextLimitError,
        ResourceContextNotFoundError,
    )
    from app.services.chat_resource_context_sources import ResourceContextScope

    skills = [item for item in frozen.resources if item.kind == "skill"]
    if not skills:
        return True
    conversation = await require_private_conversation(db, conversation_id, context)
    if not conversation.agent_id:
        return False
    scope = ResourceContextScope(context, conversation.agent_id, conversation_id)
    try:
        await ChatResourceContextResolver(db, scope).reauthorize(
            FrozenChatResourceContext(resources=skills)
        )
    except (ResourceContextNotFoundError, ResourceContextLimitError):
        return False
    except AppError as exc:
        if exc.status in (403, 404) or exc.code == "skill_held":
            return False
        raise
    return True
