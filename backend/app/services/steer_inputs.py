"""Attachments and references of an instruction for the working run (C2-c).

An instruction is handled as a run's own input is, at the two moments that matter:

* when it is accepted (``accept_extras``): the uploads must be the user's and are linked
  to the conversation, the image description destination allowed for them is frozen,
  and referenced resources are resolved and frozen, as for a queued input;
* when the run takes it (``stage_extras``): references are authorized again and become
  the same untrusted context message a run's input gets, attachments become the same
  light references the attachment middleware expands for each model call (image
  descriptions are pinned to the run as at its start), and the uploads are linked to
  the instruction's message for display.

An instruction the run did not take becomes the next run's input with the same uploads,
references and image admission (``rollover_payload``), so the next run handles them at
its start exactly as if they had been sent then.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import (
    MAX_IMAGES_PER_CALL,
    AttachmentForm,
    attachment_form,
    attachment_ref,
)
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import JsonValue
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.message_attachment import MessageAttachment
from app.schemas.chat_resource_context import ChatResourceContextRequest, FrozenChatResourceContext
from app.services.chat.attachment_inputs import model_supports_vision
from app.services.chat.attachments import link_attachments_to_conversation
from app.services.chat.document_inputs import document_refs, resolve_documents
from app.services.chat.image_description_admission import ADMISSION_KEY, capture_admission
from app.services.chat.image_descriptions import pin_description
from app.services.chat_resource_context import (
    ChatResourceContextResolver,
    ResourceContextDependencies,
)
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)
from app.services.chat_resource_context_payload import (
    apply_frozen_resource_context,
    resource_context_user_message,
)
from app.services.chat_resource_context_sources import ResourceContextScope

logger = logging.getLogger(__name__)

MAX_STEER_ATTACHMENTS = 10
EXTRAS_UNAVAILABLE = (
    "The files or resources attached to this instruction could not be read just now, "
    "so they were left out. Say so if they matter to the answer."
)
REFERENCES_WITHDRAWN = (
    "The resources this instruction referred to can no longer be read by its sender, "
    "so they were left out."
)


@dataclass(frozen=True, slots=True)
class SteerExtras:
    attachment_ids: list[str]
    image_description_admission: dict[str, JsonValue] | None
    resource_context: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class StagedExtras:
    """What the run gives the model besides the instruction's text."""

    refs: list[dict[str, str]]
    context_text: str | None


def disabled() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "STEER_ATTACHMENTS_DISABLED",
            "message": "Attachments and references can be applied to the next run only",
        },
    )


def _require_extras_allowed(attachment_count: int) -> None:
    if not settings.chat_steer_attachments_enabled:
        raise disabled()
    if attachment_count > MAX_STEER_ATTACHMENTS:
        raise HTTPException(status_code=422, detail="Too many attachments for one instruction")


async def _root_model_id(db: AsyncSession, agent_id: uuid.UUID) -> str | None:
    model_id = await db.scalar(select(Agent.model_id).where(Agent.id == agent_id))
    return str(model_id) if model_id else None


async def accept_extras(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    context: OrgContext,
    attachment_ids: Sequence[uuid.UUID],
    resources: ChatResourceContextRequest | None,
) -> SteerExtras:
    """Authorize and freeze what the instruction refers to, in the admission transaction."""
    ordered = list(dict.fromkeys(attachment_ids))
    if not ordered and resources is None:
        return SteerExtras([], None, None)
    _require_extras_allowed(len(ordered))
    admission: dict[str, JsonValue] | None = None
    if ordered:
        from app.services.ag_ui_start_effects import authorize_start_attachments

        await authorize_start_attachments(db, context, conversation_id, ordered)
        await link_attachments_to_conversation(
            db, conversation_id=conversation_id, context=context, attachment_ids=ordered
        )
        admission = await capture_admission(
            db,
            context=context,
            conversation_id=conversation_id,
            root_model_id=await _root_model_id(db, agent_id),
            attachment_ids=ordered,
        )
    frozen: dict[str, Any] | None = None
    if resources is not None:
        if not settings.document_read_v2 and any(
            r.kind in ("artifact", "file") for r in resources.resources
        ):
            raise HTTPException(503, "DOCUMENT_READ_DISABLED")
        scope = ResourceContextScope(context, agent_id, conversation_id)
        try:
            resolved = await ChatResourceContextResolver(
                db, scope, ResourceContextDependencies(defer_documents=True)
            ).resolve(resources)
        except ResourceContextNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ResourceContextLimitError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        frozen = resolved.model_dump(mode="json")
    return SteerExtras([str(item) for item in ordered], admission or None, frozen)


async def authorize_queued_extras(
    db: AsyncSession, scope: ResourceContextScope, extras: SteerExtras
) -> None:
    """Recheck ownership without changing the queue's frozen files, references, or grant."""
    _require_extras_allowed(len(extras.attachment_ids))
    if extras.attachment_ids:
        from app.services.ag_ui_start_effects import authorize_start_attachments

        await authorize_start_attachments(
            db,
            scope.context,
            scope.conversation_id,
            [uuid.UUID(item) for item in extras.attachment_ids],
            require_linked=True,
        )
    if extras.resource_context is not None:
        try:
            await ChatResourceContextResolver(db, scope).reauthorize(
                FrozenChatResourceContext.model_validate(extras.resource_context)
            )
        except ResourceContextNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


def _identity(item: Any) -> tuple[object, ...]:
    """What the sender chose; the label and role are display fields the server fills."""
    return (item.kind, item.id, item.version_id, item.message_id, item.quote, item.comment)


def same_references(
    frozen: dict[str, Any] | None, resources: ChatResourceContextRequest | None
) -> bool:
    """Whether a retried submission names the same references as the accepted one."""
    accepted = (
        [_identity(item) for item in FrozenChatResourceContext.model_validate(frozen).resources]
        if frozen
        else []
    )
    sent = [_identity(item) for item in resources.resources] if resources is not None else []
    return accepted == sent


def public_references(frozen: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The references as the client named them, without the resolved text."""
    if not frozen:
        return []
    context = FrozenChatResourceContext.model_validate(frozen)
    return [dict(item.to_public_reference()) for item in context.resources]


def rollover_payload(text: str, resource_context: dict[str, Any] | None) -> dict[str, JsonValue]:
    """The next run's input for an instruction its run did not take."""
    payload: dict[str, JsonValue] = {"messages": [{"role": "user", "content": text}]}
    if resource_context:
        payload = apply_frozen_resource_context(
            payload, FrozenChatResourceContext.model_validate(resource_context)
        )
    return payload


def _context_text(frozen: dict[str, Any]) -> str:
    rendered = resource_context_user_message(
        apply_frozen_resource_context(
            {"messages": []}, FrozenChatResourceContext.model_validate(frozen)
        )
    )
    [message] = rendered["messages"]  # type: ignore[misc]
    return str(message["content"])  # type: ignore[index]


async def _merge_admission(
    db: AsyncSession, run_id: uuid.UUID, context: OrgContext, admission: dict[str, JsonValue]
) -> None:
    """Add the instruction's allowed images to the run's own admission record.

    Only images the run does not already have are added, and only for the same root model:
    a worker may narrow what was admitted, never widen it.
    """
    images = admission.get("images")
    if not isinstance(images, dict) or not images:
        return
    run = await db.scalar(
        select(ConversationRun).where(ConversationRun.id == run_id, private_run_predicate(context))
    )
    if run is None:
        return
    metadata = dict(run.metadata_json or {})
    current = metadata.get(ADMISSION_KEY)
    if isinstance(current, dict) and current.get("root_model_id") != admission.get("root_model_id"):
        return
    merged: dict[str, Any] = dict(current) if isinstance(current, dict) else dict(admission)
    previous = merged.get("images")
    known: dict[str, Any] = dict(previous) if isinstance(previous, dict) else {}
    merged["images"] = {**images, **known}
    metadata[ADMISSION_KEY] = merged
    run.metadata_json = metadata


async def stage_extras(
    db: AsyncSession,
    rows: Sequence[ConversationRunSteer],
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    context: OrgContext,
    model_id: str | None,
    message_ids: dict[uuid.UUID, str],
) -> dict[uuid.UUID, StagedExtras]:
    """Everything a run's start does for its input's attachments and references."""
    staged: dict[uuid.UUID, StagedExtras] = {}
    carrying = [row for row in rows if row.attachment_ids or row.resource_context]
    if not carrying:
        return staged
    supports_vision = await model_supports_vision(db, model_id)
    scope = ResourceContextScope(context, agent_id, conversation_id)
    for row in carrying:
        try:
            staged[row.id] = await _stage_one(
                db,
                row,
                scope=scope,
                run_id=run_id,
                conversation_id=conversation_id,
                context=context,
                model_id=model_id,
                supports_vision=supports_vision,
                message_id=message_ids[row.id],
            )
        except SQLAlchemyError:
            raise
        except Exception:
            logger.warning("Steer %s extras could not be prepared", row.id, exc_info=True)
            staged[row.id] = StagedExtras([], EXTRAS_UNAVAILABLE)
    return staged


async def _stage_one(
    db: AsyncSession,
    row: ConversationRunSteer,
    *,
    scope: ResourceContextScope,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    context: OrgContext,
    model_id: str | None,
    supports_vision: bool | None,
    message_id: str,
) -> StagedExtras:
    context_text: str | None = None
    documents = []
    if row.resource_context:
        frozen = FrozenChatResourceContext.model_validate(row.resource_context)
        try:
            await ChatResourceContextResolver(db, scope).reauthorize(frozen)
            documents = document_refs(frozen, supports_vision)
            await resolve_documents(db, context, documents)
        except ResourceContextNotFoundError:
            documents = []
            context_text = REFERENCES_WITHDRAWN
        else:
            if any(not item.document for item in frozen.resources):
                context_text = _context_text(row.resource_context)
    refs = await _attachment_refs(
        db,
        row,
        run_id=run_id,
        conversation_id=conversation_id,
        context=context,
        model_id=model_id,
        supports_vision=supports_vision,
        message_id=message_id,
    )
    if documents:
        run = await db.scalar(
            select(ConversationRun)
            .where(
                ConversationRun.id == run_id,
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
            .with_for_update()
        )
        if not run:
            raise ResourceContextNotFoundError()
        meta = run.metadata_json or {}
        manifest = meta.get("attachment_inputs") or {}
        items = {item["id"]: item for item in manifest.get("items", [])}
        for doc in documents:
            if doc["id"] not in (row.attachment_ids or []):
                refs.append(doc)
                items[doc["id"]] = doc
        run.metadata_json = {
            **meta,
            "attachment_inputs": {**manifest, "items": list(items.values())},
        }
    return StagedExtras(refs, context_text)


async def _attachment_refs(
    db: AsyncSession,
    row: ConversationRunSteer,
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    context: OrgContext,
    model_id: str | None,
    supports_vision: bool | None,
    message_id: str,
) -> list[dict[str, str]]:
    ids = [uuid.UUID(item) for item in row.attachment_ids or []]
    if not ids:
        return []
    found = {
        attachment.id: attachment
        for attachment in await db.scalars(
            select(MessageAttachment).where(
                MessageAttachment.id.in_(ids),
                MessageAttachment.conversation_id == conversation_id,
                private_scope_predicate(MessageAttachment, context),
            )
        )
    }
    present = [found[item] for item in ids if item in found]
    refs = [
        attachment_ref(
            attachment_id=str(item.id),
            filename=item.filename,
            mime_type=item.mime_type,
            form=_form(item.mime_type, supports_vision),
        )
        for item in present
    ]
    for ref, item in zip(refs, present, strict=True):
        if item.content_sha256:
            ref["content_sha256"] = item.content_sha256
    if supports_vision is False and row.image_description_admission:
        await _merge_admission(db, run_id, context, row.image_description_admission)
        images = [ref for ref in refs if ref["form"] == "image_no_vision"]
        for ref in images[-MAX_IMAGES_PER_CALL:]:
            await pin_description(
                db,
                ref=ref,
                attachment=found[uuid.UUID(ref["id"])],
                context=context,
                conversation_id=conversation_id,
                run_id=run_id,
                root_model_id=model_id,
                question=row.text,
            )
    if present:
        from app.services.chat.attachments import link_attachments_to_message

        await link_attachments_to_message(
            db,
            attachment_ids=[item.id for item in present],
            message_id=message_id,
            context=context,
            conversation_id=conversation_id,
        )
    return refs


def _form(mime_type: str, supports_vision: bool | None) -> AttachmentForm:
    return attachment_form(mime_type, supports_vision=supports_vision)
