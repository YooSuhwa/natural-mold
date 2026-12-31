"""Rebuild only the inputs whose original authority and contents can still be proved."""

from collections.abc import Collection
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_reference.lineage import KEY, matches_object, recheck
from app.conversation_reference.queries import ReferenceScope
from app.exceptions import AppError
from app.models.conversation_artifact import ArtifactVersion
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.chat_resource_context import (
    ChatResourceContextRequest,
    ChatResourceReference,
    FrozenChatResource,
)
from app.services.artifact_storage import ArtifactStorageBackendUnavailableError
from app.services.chat_resource_context import (
    ChatResourceContextResolver,
    ResourceContextDependencies,
    ResourceContextScope,
)
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)
from app.services.chat_resource_context_payload import frozen_resource_context_from_payload


async def rebuild(
    db: AsyncSession, scope: ResourceContextScope, resources: list[FrozenChatResource]
) -> list[FrozenChatResource]:
    """Those whose contents are still there and may be read. Their names may have changed.

    A storage or an authority that does not answer now raises: that takes no right away."""
    safe = []
    for item in resources:
        if item.kind not in ("artifact", "file"):
            continue
        resolver = ChatResourceContextResolver(
            db, scope, ResourceContextDependencies(defer_documents=item.document)
        )
        try:
            request = ChatResourceReference.model_validate(item.to_public_reference())
            fresh = (
                await resolver.resolve(ChatResourceContextRequest(resources=[request]))
            ).resources[0]
        except (AppError, HTTPException) as exc:
            status = exc.status if isinstance(exc, AppError) else exc.status_code
            if status >= 500:
                raise GateRejected(GateReason.STALE_POLICY) from exc
            continue
        except (
            ResourceContextNotFoundError,
            ResourceContextLimitError,
            FileNotFoundError,
            ValueError,
        ):
            continue
        except (OSError, ArtifactStorageBackendUnavailableError) as exc:
            raise GateRejected(GateReason.STALE_POLICY) from exc
        if (fresh.version_id, fresh.content_sha256) != (item.version_id, item.content_sha256):
            continue
        if item.kind == "artifact":
            key = await db.scalar(
                select(ArtifactVersion.object_key).filter_by(
                    id=fresh.version_id, artifact_id=item.id
                )
            )
            if not key or not await matches_object(
                scope.context.tenant_id, key, fresh.content_sha256
            ):
                continue
        safe.append(fresh)
    return safe


def refers(conversation_id: UUID | InstrumentedAttribute[UUID]) -> Exists:
    """Whether a run of the chat read something of other chats."""
    run = aliased(ConversationRun)
    return (
        select(run.id)
        .where(
            run.conversation_id == conversation_id,
            run.metadata_json[KEY].as_string().is_not(None),
        )
        .exists()
    )


async def unreadable_references(
    db: AsyncSession, ctx: OrgContext, conversation_id: UUID, without: Collection[UUID] = ()
) -> list[UUID]:
    """The runs of a chat that read something of other chats which its owner may not read now."""
    return [
        run_id
        for run_id, agent_id, sources in await _references(db, ctx, conversation_id)
        if run_id not in without
        and not (
            agent_id and await recheck(db, ReferenceScope(ctx, agent_id, conversation_id), sources)
        )
    ]


async def _references(
    db: AsyncSession, ctx: OrgContext, conversation_id: UUID
) -> list[tuple[UUID, UUID | None, object]]:
    rows = await db.execute(
        select(
            ConversationRun.id, ConversationRun.agent_id, ConversationRun.metadata_json[KEY]
        ).where(ConversationRun.conversation_id == conversation_id, private_run_predicate(ctx))
    )
    return [
        (run_id, agent_id, sources) for run_id, agent_id, sources in rows if sources is not None
    ]


async def authorized(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    *,
    private: bool,
    inputs: bool,
    without: Collection[UUID] = (),
) -> bool:
    """``without``: what the reader leaves out (``withdrawn``)."""
    if private:
        if await unreadable_references(db, ctx, conversation_id, without):
            return False
    elif await _references(db, ctx, conversation_id):
        return False
    if not inputs:
        return True
    items = await db.execute(
        select(ConversationRunInput.agent_id, ConversationRunInput.input_payload).where(
            ConversationRunInput.conversation_id == conversation_id,
            owned_input_predicate(ctx),
            ConversationRunInput.status == "claimed",
        )
    )
    for agent_id, payload in items:
        try:
            frozen = frozen_resource_context_from_payload(payload)
        except HTTPException:
            return False
        if frozen:
            files = [r for r in frozen.resources if r.kind in ("file", "artifact")]
            if files and (
                not private
                or not agent_id
                or len(
                    await rebuild(db, ResourceContextScope(ctx, agent_id, conversation_id), files)
                )
                != len(files)
            ):
                return False
    return True
