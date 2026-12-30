"""The conversation state a share link publishes: one exact checkpoint, not a branch.

``build_message_tree`` follows a selected checkpoint to the newest state of its branch,
which is what the owner's chat needs and what a published record must not do.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.conversation import Conversation
from app.models.share_link import ShareLink
from app.services.thread_branch_service import (
    MessageTree,
    build_message_tree,
    build_snapshot_tree,
    checkpoint_at,
)


@dataclass(frozen=True, slots=True)
class SnapshotPin:
    checkpoint_id: str | None
    title: str | None
    at: datetime


async def _saver(db: AsyncSession, conversation: Conversation, context: OrgContext) -> Any:
    from app.agent_runtime.checkpointer import get_checkpointer
    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer

    return await conversation_checkpointer(
        str(conversation.id), context, db=db, saver=get_checkpointer
    )


async def current_pin(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> SnapshotPin:
    """What the owner sees now: the selected branch's newest state."""
    tree = await _current_tree(db, conversation, context)
    return SnapshotPin(
        tree.active_checkpoint_id, conversation.title, datetime.now(UTC).replace(tzinfo=None)
    )


async def _current_tree(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> MessageTree:
    return await build_message_tree(
        await _saver(db, conversation, context),
        str(conversation.id),
        active_checkpoint_id=conversation.active_branch_checkpoint_id,
    )


async def pinned_tree(
    db: AsyncSession, link: ShareLink, conversation: Conversation, context: OrgContext
) -> MessageTree | None:
    """The published messages, or ``None`` when the pinned state no longer exists.

    A link made before pins existed publishes what its conversation held at that time.
    """
    saver = await _saver(db, conversation, context)
    thread_id = str(conversation.id)
    checkpoint_id = link.checkpoint_id or await checkpoint_at(saver, thread_id, link.published_at)
    if checkpoint_id is None:
        return MessageTree(nodes=[], active_tip_message_id=None, active_checkpoint_id=None)
    return await build_snapshot_tree(saver, thread_id, checkpoint_id)


async def has_newer_messages(
    db: AsyncSession, link: ShareLink, conversation: Conversation, context: OrgContext
) -> bool:
    """Whether the owner's chat now shows something the link does not."""
    pinned = await pinned_tree(db, link, conversation, context)
    current = await _current_tree(db, conversation, context)
    published = [] if pinned is None else [node.message.id for node in pinned.nodes]
    return published != [node.message.id for node in current.nodes]
