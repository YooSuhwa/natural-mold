from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.error_codes import file_not_found
from app.services.artifacts.content import get_artifact_download_path
from app.services.artifacts.errors import ArtifactNotFoundError
from app.services.artifacts.library import find_script_file
from app.services.artifacts.summary import is_text_preview_artifact
from app.services.image_preview import get_or_create_image_preview_async
from app.storage.artifact_paths import is_document_work_path


@dataclass(frozen=True)
class ResolvedConversationFile:
    path: Path
    media_type: str | None
    download_name: str | None = None


async def resolve_conversation_file(
    base_dir: Path,
    conversation_id: uuid.UUID,
    file_path: str,
    variant: Literal["original", "preview"],
) -> ResolvedConversationFile:
    base = base_dir / str(conversation_id)
    resolved_base = base.resolve()
    target = (base / file_path).resolve()
    if not target.is_relative_to(resolved_base):
        raise file_not_found()
    if is_document_work_path(Path(file_path)) or is_document_work_path(
        target.relative_to(resolved_base)
    ):
        raise file_not_found()
    target_exists = await asyncio.to_thread(target.is_file)
    if not target_exists:
        raise file_not_found()

    if variant == "preview":
        preview = await get_or_create_image_preview_async(
            target,
            cache_dir=resolved_base / ".previews",
            cache_name=target.relative_to(resolved_base).as_posix(),
        )
        if preview is not None:
            return ResolvedConversationFile(
                path=preview,
                media_type="image/webp",
            )

    return ResolvedConversationFile(
        path=target,
        media_type=None,
    )


async def resolve_script_file(
    db: AsyncSession,
    context: OrgContext,
    base_dir: Path,
    conversation_id: uuid.UUID,
    file_path: str,
    variant: Literal["original", "preview"],
) -> ResolvedConversationFile:
    """A file that an approved script saved only as an artifact, behind the artifact's checks."""
    try:
        saved = await find_script_file(
            db, context=context, conversation_id=conversation_id, logical_path=file_path
        )
        _, _, path = await get_artifact_download_path(
            db,
            context=context,
            artifact_id=saved.id,
            conversation_id=conversation_id,
            version_id=saved.version_id,
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc
    if is_text_preview_artifact(saved):
        return ResolvedConversationFile(path, "text/plain", saved.display_name)
    if variant == "preview":
        preview = await get_or_create_image_preview_async(
            path,
            cache_dir=base_dir / str(conversation_id) / ".previews",
            cache_name=str(saved.version_id),
        )
        if preview is not None:
            return ResolvedConversationFile(preview, "image/webp")
    return ResolvedConversationFile(path, saved.mime_type)
