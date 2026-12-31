from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import current_run_fence
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.team.withdrawn import tainted_jobs

if TYPE_CHECKING:
    from app.conversation_runs.inbox import InboxItem
    from app.schemas.chat_resource_context import FrozenChatResourceContext

type ResultOrigins = dict[UUID, tuple[UUID | None, UUID | None]]


def result_origins(
    items: Iterable[ConversationRunInput | ConversationRunSteer | InboxItem],
) -> ResultOrigins:
    return {
        item.id: (item.sender_task_id, item.sender_conversation_id)
        for item in items
        if item.source == SUBAGENT_RESULT
    }


async def hidden_results(
    db: AsyncSession, context: OrgContext, origins: ResultOrigins
) -> set[UUID]:
    if not origins:
        return set()
    jobs = {job for job, _ in origins.values() if job is not None}
    readable = await readable_job_conversations(db, context, job_ids=jobs, propagate_outage=True)
    fence = current_run_fence()
    for job in await tainted_jobs(db, fence.withdrawn) if fence else ():
        readable.pop(job, None)
    return {
        uid
        for uid, (job, child) in origins.items()
        if not job or not child or readable.get(job) != child
    }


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
