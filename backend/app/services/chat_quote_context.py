from __future__ import annotations

import hashlib
import json

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.message_utils import parse_msg_id
from app.authz.org_context import OrgContext
from app.exceptions import NotFoundError
from app.guardrails.history import has_refusal_record, viewer_copy
from app.models.conversation import Conversation
from app.schemas.chat_resource_context import (
    MAX_RESOURCE_CONTEXT_ITEM_BYTES,
    ChatResourceReference,
    FrozenChatResource,
)
from app.services.chat.message_membership import shown_messages
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)


async def freeze_message_quote(
    conversation: Conversation,
    reference: ChatResourceReference,
    *,
    db: AsyncSession,
    context: OrgContext,
    here: bool = False,
) -> FrozenChatResource:
    """Bind a user-selected excerpt to an owned, visible message at acceptance.

    Rendered Markdown selections need not be byte-identical to source Markdown.
    The selection is explicitly user-supplied reference data, never a verified
    verbatim quotation or trusted instruction. Message identity is server checked.

    ``here``: quoted in the chat itself, so what its screen still shows can be quoted.
    """
    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.services.thread_branch_service import build_message_tree

    thread_id, shown = str(conversation.id), None
    try:
        saver = await conversation_checkpointer(thread_id, context, db=db)
    except NotFoundError:
        if not here:
            raise
        shown = await shown_messages(db, conversation, context)
        saver = await conversation_checkpointer(thread_id, context, db=db, goes_on=True)
    tree = await build_message_tree(
        saver,
        thread_id,
        active_checkpoint_id=conversation.active_branch_checkpoint_id,
        include_refusal_records=True,
    )
    originals = [node.message for node in tree.nodes]
    for index, (message, projected) in enumerate(
        zip(originals, viewer_copy(originals, branch_records=tree.refusal_records), strict=True)
    ):
        public_id = str(parse_msg_id(message.id, conversation.id, index))
        if reference.message_id not in {message.id, public_id}:
            continue
        if (
            projected is not message
            or has_refusal_record(message)
            or message.type not in {"human", "ai"}
            or (shown is not None and public_id not in shown)
        ):
            raise ResourceContextNotFoundError()
        text = json.dumps(
            {
                "source_message_id": reference.message_id,
                "source_role": message.type,
                "user_selected_excerpt": reference.quote,
                "user_comment": reference.comment,
            },
            ensure_ascii=False,
        )
        byte_count = len(text.encode())
        if byte_count > MAX_RESOURCE_CONTEXT_ITEM_BYTES:
            raise ResourceContextLimitError(byte_count, MAX_RESOURCE_CONTEXT_ITEM_BYTES)
        return FrozenChatResource(
            kind="conversation",
            id=conversation.id,
            resolved_label=conversation.title or "Untitled conversation",
            label=conversation.title,
            message_id=reference.message_id,
            quote=reference.quote,
            comment=reference.comment,
            message_role="user" if message.type == "human" else "assistant",
            mime_type="text/plain",
            text=text,
            source_version=f"checkpoint:{tree.active_checkpoint_id}",
            content_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
    raise ResourceContextNotFoundError()
