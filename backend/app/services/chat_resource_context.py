from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.guardrails.history import has_refusal_record, model_copy
from app.models.conversation import ROOM_SOURCE, Conversation
from app.schemas.chat_resource_context import (
    MAX_RESOURCE_CONTEXT_ITEM_BYTES,
    MAX_RESOURCE_CONTEXT_TOTAL_BYTES,
    ChatResourceContextRequest,
    ChatResourceReference,
    FrozenChatResource,
    FrozenChatResourceContext,
)
from app.services.artifact_storage import ArtifactStorageBackend, get_artifact_storage_backend
from app.services.chat.document_inputs import check_selection
from app.services.chat_quote_context import freeze_message_quote
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)
from app.services.chat_resource_context_sources import (
    ArtifactSourceRequest,
    LoadedResource,
    ResourceContextScope,
    load_artifact_source,
    load_file_source,
    load_skill_source,
    owned_conversation,
)

UNTITLED_CONVERSATION = "Untitled conversation"


@dataclass(frozen=True, slots=True)
class ConversationTranscript:
    text: str
    checkpoint_id: str | None
    has_refusal_record: bool


@dataclass(frozen=True, slots=True)
class ResourceContextDependencies:
    artifact_storage: ArtifactStorageBackend | None = None
    defer_documents: bool = False


class ChatResourceContextResolver:
    """Authorize resource identifiers and freeze bounded user-context snapshots."""

    def __init__(
        self,
        db: AsyncSession,
        scope: ResourceContextScope,
        dependencies: ResourceContextDependencies | None = None,
    ) -> None:
        self._db = db
        self._scope = scope
        self._dependencies = dependencies or ResourceContextDependencies()

    async def _require_personal_destination(self) -> None:
        await require_private_actor(self._db, self._scope.context)
        destination = await owned_conversation(self._db, self._scope, self._scope.conversation_id)
        if destination.source == ROOM_SOURCE:
            raise ResourceContextNotFoundError()

    async def resolve(
        self, request: ChatResourceContextRequest, *, require_refusal_record: bool = False
    ) -> FrozenChatResourceContext:
        await self._require_personal_destination()
        resources: list[FrozenChatResource] = []
        total_bytes = 0
        for reference in request.resources:
            frozen = await self._resolve_one(
                reference, require_refusal_record=require_refusal_record
            )
            size = len(frozen.text.encode("utf-8"))
            if frozen.annotations:
                size += frozen.annotations.byte_size()
                if size > MAX_RESOURCE_CONTEXT_ITEM_BYTES:
                    raise ResourceContextLimitError(size, MAX_RESOURCE_CONTEXT_ITEM_BYTES)
            total_bytes += size
            if total_bytes > MAX_RESOURCE_CONTEXT_TOTAL_BYTES:
                raise ResourceContextLimitError(total_bytes, MAX_RESOURCE_CONTEXT_TOTAL_BYTES)
            resources.append(frozen)
        return FrozenChatResourceContext(resources=resources)

    async def reauthorize(self, context: FrozenChatResourceContext) -> FrozenChatResourceContext:
        """Recheck access without refreshing or replacing stored snapshot text."""

        await self._require_personal_destination()
        for resource in context.resources:
            reference = ChatResourceReference(
                kind=resource.kind,
                id=resource.id,
                version_id=resource.version_id,
                document_selection=resource.document_selection,
                annotations=resource.annotations,
                label=resource.label,
                message_id=resource.message_id,
                quote=resource.quote,
                comment=resource.comment,
                message_role=resource.message_role,
            )
            await check_selection(
                self._db,
                self._scope.context,
                self._scope.conversation_id,
                reference,
                resource.content_sha256,
            )
            match resource.kind:
                case "file":
                    await load_file_source(self._db, self._scope, reference)
                case "artifact":
                    await load_artifact_source(
                        self._db,
                        self._scope,
                        ArtifactSourceRequest(
                            reference=reference,
                            storage=self._artifact_storage(),
                        ),
                    )
                case "skill":
                    current = await load_skill_source(self._db, self._scope, reference)
                    if (
                        current.description is not None
                        or resource.source_version.startswith("skill-description:")
                    ) and (
                        current.description != resource.text
                        or current.source_version != resource.source_version
                        or current.resolved_label != resource.resolved_label
                        or current.content_sha256 != resource.content_sha256
                    ):
                        raise ResourceContextNotFoundError()
                case "conversation":
                    await owned_conversation(self._db, self._scope, resource.id)
                case unreachable:
                    assert_never(unreachable)
        return context

    async def _resolve_one(
        self, reference: ChatResourceReference, *, require_refusal_record: bool
    ) -> FrozenChatResource:
        match reference.kind:
            case "file":
                return await self._freeze_loaded(
                    await load_file_source(self._db, self._scope, reference)
                )
            case "artifact":
                return await self._freeze_loaded(
                    await load_artifact_source(
                        self._db,
                        self._scope,
                        ArtifactSourceRequest(
                            reference=reference,
                            storage=self._artifact_storage(),
                        ),
                    )
                )
            case "skill":
                return await self._freeze_loaded(
                    await load_skill_source(self._db, self._scope, reference)
                )
            case "conversation":
                conversation = await owned_conversation(self._db, self._scope, reference.id)
                if reference.message_id is not None:
                    return await freeze_message_quote(
                        conversation,
                        reference,
                        db=self._db,
                        context=self._scope.context,
                        here=conversation.id == self._scope.conversation_id,
                    )
                transcript = await _conversation_transcript(
                    conversation, db=self._db, context=self._scope.context
                )
                if require_refusal_record and not transcript.has_refusal_record:
                    raise ResourceContextNotFoundError()
                text = _truncate_utf8(transcript.text, MAX_RESOURCE_CONTEXT_ITEM_BYTES)
                digest = hashlib.sha256(text.encode()).hexdigest()
                source_version = (
                    f"checkpoint:{transcript.checkpoint_id}"
                    if transcript.checkpoint_id is not None
                    else f"sha256:{digest}"
                )
                return FrozenChatResource(
                    kind=reference.kind,
                    id=reference.id,
                    label=reference.label,
                    resolved_label=(
                        UNTITLED_CONVERSATION
                        if transcript.has_refusal_record
                        else conversation.title or UNTITLED_CONVERSATION
                    ),
                    mime_type="text/plain",
                    source_version=source_version,
                    content_sha256=digest,
                    text=text,
                )
            case unreachable:
                assert_never(unreachable)

    async def _freeze_loaded(self, loaded: LoadedResource) -> FrozenChatResource:
        document = self._dependencies.defer_documents and (
            loaded.reference.kind in {"artifact", "file"}
            and (settings.document_read_v2 or loaded.path is not None)
        )
        if self._dependencies.defer_documents and loaded.reference.annotations and not document:
            raise ResourceContextNotFoundError()
        if loaded.reference.document_selection and (not document or not settings.document_read_v2):
            raise ResourceContextNotFoundError()
        await check_selection(
            self._db,
            self._scope.context,
            self._scope.conversation_id,
            loaded.reference,
            loaded.content_sha256,
        )
        content_available = loaded.path is not None or loaded.description is not None
        if document:
            text = ""
        elif loaded.description is not None:
            text = loaded.description
        elif loaded.path is not None:
            raw = await run_in_threadpool(
                _read_prefix,
                loaded.path,
                MAX_RESOURCE_CONTEXT_ITEM_BYTES + 1,
            )
            text = _truncate_utf8(
                raw.decode("utf-8", errors="replace"), MAX_RESOURCE_CONTEXT_ITEM_BYTES
            )
        else:
            text = (
                f"Binary content unavailable; name={loaded.resolved_label}; "
                f"mime={loaded.mime_type}; size={loaded.binary_size or 0}; "
                f"sha256={loaded.content_sha256}"
            )
        editing = {}
        if loaded.reference.working_generation:
            from app.services.artifacts.working_document import freeze

            editing = await freeze(
                self._db, self._scope.context, self._scope.conversation_id, loaded.reference
            )
        return FrozenChatResource(
            **editing,
            kind=loaded.reference.kind,
            id=loaded.reference.id,
            version_id=loaded.reference.version_id,
            document_selection=loaded.reference.document_selection,
            annotations=loaded.reference.annotations,
            label=loaded.reference.label,
            resolved_label=loaded.resolved_label,
            mime_type=loaded.mime_type,
            source_version=loaded.source_version,
            content_sha256=loaded.content_sha256,
            text=text,
            content_available=content_available,
            document=document,
            source_conversation=loaded.source_conversation,
        )

    def _artifact_storage(self) -> ArtifactStorageBackend:
        return self._dependencies.artifact_storage or get_artifact_storage_backend()


async def _conversation_transcript(
    conversation: Conversation, *, db: AsyncSession, context: OrgContext
) -> ConversationTranscript:
    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.agent_runtime.message_utils import content_to_text
    from app.services.thread_branch_service import build_message_tree

    tree = await build_message_tree(
        await conversation_checkpointer(str(conversation.id), context, db=db),
        str(conversation.id),
        active_checkpoint_id=conversation.active_branch_checkpoint_id,
        include_refusal_records=True,
    )
    lines: list[str] = []
    messages = [node.message for node in tree.nodes]
    for message in model_copy(messages, branch_records=tree.refusal_records):
        if message.type in {"human", "ai"} and (text := content_to_text(message.content)):
            role = "user" if message.type == "human" else "assistant"
            lines.append(f"{role}: {text}")
    return ConversationTranscript(
        text="\n".join(lines),
        checkpoint_id=tree.active_checkpoint_id,
        has_refusal_record=bool(tree.refusal_records) or any(map(has_refusal_record, messages)),
    )


def _read_prefix(path: Path, byte_count: int) -> bytes:
    with path.open("rb") as file_obj:
        return file_obj.read(byte_count)


def _truncate_utf8(value: str, maximum_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= maximum_bytes:
        return value
    return encoded[:maximum_bytes].decode("utf-8", errors="ignore")


__all__ = [
    "ChatResourceContextResolver",
    "ConversationTranscript",
    "ResourceContextDependencies",
    "ResourceContextScope",
]
