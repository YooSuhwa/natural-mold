"""Keep an AG-UI queue item a single, server-identified user turn across edits."""

from __future__ import annotations

from typing import Literal, cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import ConflictError
from app.models.conversation import PRIVATE_CHAT_SOURCES, WORKFLOW_EDIT_SOURCE, Conversation
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.schemas.chat_resource_context import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    PUBLIC_RESOURCE_CONTEXT_KEY,
)
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY, is_omitted_user_message
from app.services.ag_ui_queue_branch import bound_ag_ui_input, claimed_default_branch
from app.services.ag_ui_start_effects import authorize_start_attachments
from app.services.ag_ui_start_input import OMITTED_MEDIA_SUFFIX, validate_chat_text
from app.services.chat_resource_context_payload import public_resource_context_from_payload


class _TextPart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["text"]
    text: str


class QueueTextMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["user"]
    id: str | None = None
    content: str | list[_TextPart]
    metadata: dict[str, JsonValue] = Field(default_factory=dict, max_length=0)

    @property
    def text(self) -> str:
        return (
            self.content
            if isinstance(self.content, str)
            else "".join(part.text for part in self.content)
        )


def _invalid_stored_input() -> HTTPException:
    return HTTPException(409, "The stored AG-UI input no longer matches its command")


def _stored_omission(queued: ConversationRunInput, *, workflow: bool = False) -> bool:
    """Validate even rows updated by a worker running the old graph-input editor."""
    payload = queued.input_payload
    allowed_keys = {"messages", INTERNAL_RESOURCE_CONTEXT_KEY}
    if workflow:
        allowed_keys = {"messages", "workflow_revision"}
    if (
        queued.source != "chat"
        or not isinstance(payload, dict)
        or payload.keys() - allowed_keys
        or ("workflow_revision" in payload) != workflow
    ):
        raise _invalid_stored_input()
    messages = payload.get("messages")
    if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
        raise _invalid_stored_input()
    message = messages[0]
    keys = {"role", "id", "content"}
    if (
        message.get("role") != "user"
        or message.get("id") != str(queued.id)
        or not isinstance(text := message.get("content"), str)
    ):
        raise _invalid_stored_input()
    validate_chat_text(text)
    omitted = is_omitted_user_message(message)
    revision = payload.get("workflow_revision")
    if workflow and (
        type(revision) is not int
        or revision < 1
        or not text.strip()
        or len(text) > 4000
        or omitted
        or queued.attachment_ids
    ):
        raise _invalid_stored_input()
    if omitted:
        if not queued.client_request_id.endswith(OMITTED_MEDIA_SUFFIX):
            raise _invalid_stored_input()
        keys.add("additional_kwargs")
    if set(message) != keys or (
        not text.strip()
        and not omitted
        and not queued.attachment_ids
        and not public_resource_context_from_payload(payload)
    ):
        raise _invalid_stored_input()
    return omitted


async def _authorized_omission(
    db: AsyncSession, context: OrgContext, queued: ConversationRunInput, *, workflow: bool = False
) -> bool:
    omitted = _stored_omission(queued, workflow=workflow)
    try:
        if not isinstance(queued.attachment_ids, list):
            raise ValueError
        uploads = [UUID(value) for value in queued.attachment_ids]
    except (AttributeError, TypeError, ValueError) as exc:
        raise _invalid_stored_input() from exc
    await authorize_start_attachments(
        db, context, queued.conversation_id, uploads, require_linked=True
    )
    return omitted


async def validate_ag_ui_queue_delivery(
    db: AsyncSession,
    context: OrgContext,
    queued: ConversationRunInput,
    *,
    selected_checkpoint_id: str | None = None,
    conversation_source: str | None = None,
) -> bool:
    """Return the true omission marker only after verifying its bound input and files."""
    if not await db.scalar(select(bound_ag_ui_input(context, queued.conversation_id, queued.id))):
        return False
    if queued.source == "chat":
        from app.services.moldy_selections import selected

        await selected(db, context, queued.conversation_id, queued.id)
    if (
        selected_checkpoint_id is not None
        and queued.source == "chat"
        and queued.checkpoint_id is None
        and not await claimed_default_branch(db, context, queued)
    ):
        raise ConflictError(
            "queue_branch_unpinned", "The queued run has no recorded branch checkpoint"
        )
    return await _authorized_omission(
        db, context, queued, workflow=conversation_source == WORKFLOW_EDIT_SOURCE
    )


async def public_queue_edit(
    db: AsyncSession,
    context: OrgContext,
    queued: ConversationRunInput,
    payload: dict[str, JsonValue],
) -> dict[str, JsonValue]:
    """Preserve native graph edits for legacy rows; validate a bound command's user delta."""
    if not await db.scalar(select(bound_ag_ui_input(context, queued.conversation_id, queued.id))):
        return payload
    from app.services.moldy_selections import require_preserved_choices

    source = await db.scalar(
        select(Conversation.source).where(Conversation.id == queued.conversation_id)
    )
    if source in PRIVATE_CHAT_SOURCES:
        raise HTTPException(422, "Private chat inputs cannot be edited in the queue")
    omitted = await _authorized_omission(db, context, queued)
    if payload.keys() - {"messages", PUBLIC_RESOURCE_CONTEXT_KEY}:
        raise HTTPException(422, "Unsupported AG-UI queue input fields")
    messages = payload.get("messages")
    if not isinstance(messages, list) or len(messages) != 1:
        raise HTTPException(422, "A queue edit requires one user message")
    try:
        edit = QueueTextMessage.model_validate(messages[0])
    except ValidationError as exc:
        raise HTTPException(422, "Invalid AG-UI queue message") from exc
    if edit.id is not None and edit.id != str(queued.id):
        raise HTTPException(422, "A queue edit cannot replace the bound user message")
    text = edit.text
    await require_preserved_choices(db, context, queued, text)
    validate_chat_text(text)
    message: dict[str, JsonValue] = {"role": "user", "id": str(queued.id), "content": text}
    if omitted and not text.strip():
        message["content"] = ""
        message["additional_kwargs"] = {OMITTED_MEDIA_KEY: True}
    normalized: dict[str, JsonValue] = {"messages": [message]}
    if PUBLIC_RESOURCE_CONTEXT_KEY in payload:
        normalized[PUBLIC_RESOURCE_CONTEXT_KEY] = payload[PUBLIC_RESOURCE_CONTEXT_KEY]
    else:
        refs = public_resource_context_from_payload(queued.input_payload)
        if refs:
            normalized[PUBLIC_RESOURCE_CONTEXT_KEY] = [
                cast("dict[str, JsonValue]", dict(ref)) for ref in refs
            ]
    if (
        not text.strip()
        and not omitted
        and not queued.attachment_ids
        and not normalized.get(PUBLIC_RESOURCE_CONTEXT_KEY)
    ):
        raise HTTPException(
            422, "An edited user message requires text, an attachment, or a resource"
        )
    return normalized
