"""Assemble a fork from a private checkpoint and the submitted graph input."""

from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.services.chat_resource_context_payload import resource_context_user_message
from app.services.conversation_graph_messages import messages_from_protocol_input


async def build_protocol_fork(
    db: AsyncSession,
    context: OrgContext,
    *,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    stored: dict[str, Any],
    has_attachments: bool,
) -> dict[str, Any]:
    # Render references while messages are still JSON. Rendering after the fork would
    # replace its LangGraph Overwrite, dropping the branch history and the edited text.
    submitted = messages_from_protocol_input(stored)
    materialized = resource_context_user_message(stored)
    append = submitted if materialized is stored else messages_from_protocol_input(materialized)
    if has_attachments and not submitted:
        # A file-only edit owns its files even when it also cites a resource excerpt.
        append.append(HumanMessage(content=""))
    return await _fork_overwrite_input(
        db=db,
        context=context,
        conversation_id=conversation_id,
        checkpoint_id=checkpoint_id,
        append_messages=append,
        drop_trailing_assistant=not submitted and not has_attachments,
    )


async def _fork_overwrite_input(
    *,
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    append_messages: list[BaseMessage],
    drop_trailing_assistant: bool = False,
) -> dict[str, Any]:
    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.services.thread_branch_service import build_fork_overwrite_input

    return await build_fork_overwrite_input(
        await conversation_checkpointer(str(conversation_id), context, db=db),
        str(conversation_id),
        checkpoint_id,
        append=append_messages,
        drop_trailing_assistant=drop_trailing_assistant,
        track_attachment_input=True,
    )
