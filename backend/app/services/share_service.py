"""Share service — owner-side create/revoke + public-side resolve.

A "share" is one row in ``share_links`` carrying a URL-safe ``share_token``.
The owner endpoint is idempotent: calling create twice on the same
conversation returns the existing active row instead of issuing a new token.
Revocation is a soft delete (``revoked_at``) so subsequent visits 404 while
the row remains for audit. Public resolution joins through to the owning
conversation + agent so the read-only page can render the agent identity
without leaking owner / debug fields.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_execution_scope import (
    AgentExecutionTarget,
    assert_agent_tree_executable,
    load_agent_tree_for_execution,
)
from app.authz.conversation_scope import require_private_conversation, resolve_conversation_actor
from app.authz.org_context import OrgContext
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.published_conversation import PublishedConversationContext
from app.authz.scoping import private_scope_predicate, private_scoped
from app.error_codes import (
    agent_not_found,
    conversation_not_found,
    public_share_links_disabled,
    share_not_found,
)
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.conversation import (
    INDEPENDENT_JOB_SOURCE,
    PRIVATE_CHAT_SOURCES,
    ROOM_SOURCE,
    Conversation,
)
from app.models.organization import Organization, Tenant
from app.models.share_link import ShareLink
from app.services.agent_lifecycle_locks import read_agent_tree

__all__ = [
    "create_or_get_active_share",
    "get_active_share_for_conversation",
    "get_share_by_token",
    "has_unpublished_changes",
    "revoke_share",
    "update_share_snapshot",
]


def _new_token() -> str:
    """22-char URL-safe token (16 bytes of entropy)."""
    return secrets.token_urlsafe(16)


@dataclass(frozen=True, slots=True)
class PublicShare:
    link: ShareLink
    conversation: Conversation
    agent: Agent
    context: OrgContext


async def get_active_share_for_conversation(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext, *, lock: bool = False
) -> ShareLink | None:
    await require_private_actor(db, context)
    query = private_scoped(select(ShareLink), ShareLink, context)
    result = await db.execute(
        (query.with_for_update() if lock else query)
        .where(ShareLink.conversation_id == conversation_id)
        .where(
            select(Conversation.id)
            .where(
                Conversation.id == ShareLink.conversation_id,
                private_scope_predicate(Conversation, context),
            )
            .exists()
        )
        .execution_options(populate_existing=True)
        .where(ShareLink.revoked_at.is_(None))
        .order_by(ShareLink.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def public_links_allowed(db: AsyncSession, org_id: uuid.UUID) -> bool:
    """The organization's ``allow_public_share_links`` setting (default on)."""
    settings = await db.scalar(
        select(Organization.settings)
        .where(Organization.id == org_id)
        .execution_options(autoflush=False)
    )
    return (settings or {}).get("allow_public_share_links") is not False


async def public_share_open(db: AsyncSession, link: ShareLink) -> bool:
    """I-08 (8.9 "공개 공유 링크"): the link's own company is active, its organization is
    active and belongs to that company, and the organization allows public links."""
    row = (
        await db.execute(
            select(Organization.settings)
            .join(Tenant, Tenant.id == Organization.tenant_id)
            .where(
                Organization.id == link.org_id,
                Organization.tenant_id == link.tenant_id,
                Organization.status == "active",
                Tenant.status == "active",
            )
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    return row is not None and (row[0] or {}).get("allow_public_share_links") is not False


async def share_token_owner(db: AsyncSession, token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(company, conversation owner) of an active token: rate bucket and session scope only.

    The owner is the identity the public message reads resolve (``resolve_conversation_actor``).
    """
    row = (
        await db.execute(
            select(ShareLink.tenant_id, Conversation.user_id)
            .join(Conversation, Conversation.id == ShareLink.conversation_id)
            .where(ShareLink.share_token == token, ShareLink.revoked_at.is_(None))
            .execution_options(autoflush=False)
            .limit(1)
        )
    ).one_or_none()
    return None if row is None else (row.tenant_id, row.user_id)


async def _publishable(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> Conversation:
    conversation = await require_private_conversation(db, conversation_id, context)
    from app.team.context import can_read_thread

    if conversation.source in PRIVATE_CHAT_SOURCES or not await can_read_thread(
        db, context, conversation.id, public=True
    ):
        raise conversation_not_found()
    if not await public_links_allowed(db, context.org_id):
        raise public_share_links_disabled()
    if conversation.agent_id is None:
        raise agent_not_found()
    await load_agent_tree_for_execution(db, AgentExecutionTarget(conversation.agent_id, context))
    return conversation


async def create_or_get_active_share(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> ShareLink:
    conversation = await _publishable(db, conversation.id, context)
    existing = await get_active_share_for_conversation(db, conversation.id, context)
    if existing is not None:
        return existing

    link = ShareLink(
        share_token=_new_token(),
        conversation_id=conversation.id,
        created_by=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        **await _current_state(db, conversation, context),
    )
    db.add(link)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        winner = await get_active_share_for_conversation(db, conversation.id, context)
        if winner is None:
            raise
        return winner
    await db.refresh(link)
    return link


async def _current_state(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> dict[str, Any]:
    """Messages, title and file versions of one moment: together they are the published record."""
    from app.services.share_snapshot import current_pin

    pin = await current_pin(db, conversation, context)
    return {
        "checkpoint_id": pin.checkpoint_id,
        "snapshot_title": pin.title,
        "snapshot_at": pin.at,
        "artifact_versions": await _file_versions(db, conversation, context),
    }


async def _file_versions(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> dict[str, str]:
    from app.services.artifacts.library import list_conversation_artifacts

    cards = await list_conversation_artifacts(db, context=context, conversation_id=conversation.id)
    return {
        str(a.id): str(a.version_id)
        for a in cards
        if a.conversation_id == conversation.id and a.status == "ready"
    }


async def has_unpublished_changes(
    db: AsyncSession, link: ShareLink, conversation: Conversation, context: OrgContext
) -> bool:
    """Whether publishing again would change the title, files or messages people see."""
    from app.services.share_snapshot import has_newer_messages

    if link.snapshot_title != conversation.title:
        return True
    pinned = link.artifact_versions
    if pinned is not None and pinned != await _file_versions(db, conversation, context):
        return True
    return await has_newer_messages(db, link, conversation, context)


async def update_share_snapshot(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> ShareLink:
    """Publish the conversation as it is now under the link people already have."""
    conversation = await _publishable(db, conversation.id, context)
    state = await _current_state(db, conversation, context)
    link = await get_active_share_for_conversation(db, conversation.id, context, lock=True)
    if link is None:
        raise share_not_found()
    for name, value in state.items():
        setattr(link, name, value)
    await db.commit()
    await db.refresh(link)
    return link


async def revoke_share(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> list[str]:
    """Soft-delete every active share link for the conversation.

    Returns the list of tokens that were just revoked so the caller can drop
    them from any auth-free snapshot cache. Empty list means the conversation
    had no active share to begin with (idempotent).
    """
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    owned = private_scoped(
        select(Conversation.id).where(Conversation.id == conversation_id), Conversation, context
    )
    if await db.scalar(owned) is None:
        return []
    token_result = await db.execute(
        private_scoped(select(ShareLink.share_token), ShareLink, context)
        .where(ShareLink.conversation_id == conversation_id)
        .where(ShareLink.revoked_at.is_(None))
    )
    tokens = [token for (token,) in token_result.all()]
    if not tokens:
        return []

    await db.execute(
        update(ShareLink)
        .where(
            ShareLink.org_id == context.org_id,
            ShareLink.tenant_id == context.tenant_id,
            ShareLink.created_by == context.user_id,
        )
        .where(ShareLink.conversation_id == conversation_id)
        .where(ShareLink.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC).replace(tzinfo=None))
    )
    await db.commit()
    return tokens


async def get_share_by_token(db: AsyncSession, token: str) -> ShareLink | None:
    """Resolve a token to its share row, only when still active."""
    result = await db.execute(
        select(ShareLink)
        .execution_options(populate_existing=True, autoflush=False)
        .where(ShareLink.share_token == token)
        .where(ShareLink.revoked_at.is_(None))
        .limit(1)
    )
    return result.scalar_one_or_none()


async def load_share_with_conversation_and_agent(
    db: AsyncSession, token: str
) -> PublicShare | None:
    """Single-pass fetch for the public view: share → conversation → agent."""
    with db.no_autoflush:
        result = await db.execute(
            select(ShareLink)
            .execution_options(populate_existing=True, autoflush=False)
            .where(ShareLink.share_token == token)
            .where(ShareLink.revoked_at.is_(None))
            .limit(1)
        )
        link = result.scalar_one_or_none()
        if link is None or not await public_share_open(db, link):
            return None

        conv_result = await db.execute(
            select(Conversation)
            .execution_options(populate_existing=True, autoflush=False)
            .where(Conversation.id == link.conversation_id)
        )
        conversation = conv_result.scalar_one_or_none()
        if (
            conversation is None
            or conversation.agent_id is None
            or conversation.source in PRIVATE_CHAT_SOURCES
            or conversation.source == ROOM_SOURCE
        ):
            return None
        if (link.created_by, link.org_id, link.tenant_id) != (
            conversation.user_id,
            conversation.org_id,
            conversation.tenant_id,
        ):
            return None
        try:
            owner_context = await resolve_conversation_actor(
                db, conversation.id, conversation.user_id
            )
            from app.team.context import can_read_thread

            if not await can_read_thread(db, owner_context, conversation.id, public=True):
                return None
            from app.services.returned_turns import withdrawn_result_runs

            if await withdrawn_result_runs(db, owner_context, conversation.id):
                return None
            snapshot = await read_agent_tree(db, conversation.agent_id)
            assert_agent_tree_executable(snapshot, owner_context)
        except AppError:
            return None
        agent = await db.scalar(
            select(Agent)
            .where(
                Agent.id == conversation.agent_id,
                private_scope_predicate(Agent, owner_context),
            )
            .execution_options(populate_existing=True, autoflush=False)
        )
        if agent is None:
            return None
        if conversation.source == INDEPENDENT_JOB_SOURCE:
            owner_context = PublishedConversationContext(
                user_id=link.created_by,
                org_id=link.org_id,
                tenant_id=link.tenant_id,
                published_conversation_id=link.conversation_id,
            )
        return PublicShare(link, conversation, agent, owner_context)
