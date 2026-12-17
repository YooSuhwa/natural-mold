"""Publish one checked result per private conversation and request."""

import hashlib
import uuid
from collections.abc import Awaitable, Callable

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.config import settings
from app.models.document_editing import DocumentCopyRequest
from app.schemas.document_editing import EditorInput
from app.services.artifacts import document_engine, proposals, working_copies


class OutputRequest(EditorInput):
    target_conversation_id: uuid.UUID
    request_id: uuid.UUID


async def publish(
    db: AsyncSession,
    context: OrgContext,
    body: OutputRequest,
    *,
    operation: str,
    name: str,
    mime: str,
    build: Callable[[], Awaitable[bytes]],
    metadata: dict,
    generation_target: str | None = None,
    authorize_publication: Callable[[], Awaitable[None]] | None = None,
    recheck: Callable[[], Awaitable[uuid.UUID | None]] | None = None,
) -> tuple[dict, bool]:
    digest = hashlib.sha256((operation + "\0" + body.model_dump_json()).encode()).hexdigest()
    target_id = body.target_conversation_id
    data = None
    chat_run_id = None
    for lock in (False, True):
        if not settings.document_editor_enabled or not settings.artifact_revisions:
            raise HTTPException(503, "DOCUMENT_EDITOR_DISABLED")
        await resolve_private_actor(
            db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
        )
        if lock and authorize_publication:
            await authorize_publication()
        target = await proposals.destination(db, context, target_id, lock=lock)
        if lock and recheck:
            chat_run_id = await recheck()
        prior = await db.get(DocumentCopyRequest, (target_id, body.request_id))
        if prior:
            if prior.request_hash != digest:
                raise HTTPException(409, "REQUEST_CONFLICT")
            item = await proposals.source(db, context, prior.artifact_id)
            return working_copies.version_result(
                await proposals.version(db, item, prior.version_id)
            ), False
        if generation_target and document_engine.image(generation_target) != metadata["engine"]:
            raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
        if not lock:
            data = await build()
    if not data:
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED")
    version = await working_copies.register_document(
        db,
        context,
        target_id,
        target.agent_id,
        name=name,
        mime=mime,
        data=data,
        operation=operation,
        publication_id=uuid.uuid5(target_id, f"{operation}:{body.request_id}"),
        metadata=metadata,
        chat_run_id=chat_run_id,
    )
    db.add(
        DocumentCopyRequest(
            target_id=target_id,
            request_id=body.request_id,
            request_hash=digest,
            artifact_id=version.artifact_id,
            version_id=version.id,
        )
    )
    result = working_copies.version_result(version)
    if authorize_publication is None:
        await db.commit()
    else:
        await db.flush()
    return result, True
