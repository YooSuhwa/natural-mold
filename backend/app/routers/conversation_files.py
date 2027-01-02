from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.config import settings
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
)
from app.exceptions import NotFoundError
from app.schemas.conversation import FileItem
from app.security.protected_responses import NO_STORE
from app.services import chat_service
from app.services.conversation_file_service import (
    resolve_conversation_file,
    resolve_script_file,
)
from app.services.goal_sandbox_file_reads import ConversationFileResponse

router = APIRouter(tags=["conversations"])


@router.get(
    "/api/conversations/{conversation_id}/files",
    response_model=list[FileItem],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_conversation_files(
    conversation_id: uuid.UUID,
    context: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> list[FileItem]:
    """Unified conversation file list (D12): generated artifacts + sent
    attachments, normalized and created_at-sorted (newest first).

    Distinct path from ``/files/{file_path:path}`` below (which serves one
    generated file by path) — FastAPI never conflates ``/files`` with
    ``/files/<segment>``. Ownership-guarded like every conversation read.
    """

    return await chat_service.list_conversation_files(
        db, user_id=user.id, conversation_id=conversation_id, context=context
    )


@router.get(
    "/api/conversations/{conversation_id}/files/{file_path:path}",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_file(
    conversation_id: uuid.UUID,
    file_path: str,
    variant: Literal["original", "preview"] = Query("original"),
    context: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
) -> ConversationFileResponse:
    folder = Path(settings.conversation_output_dir)
    try:
        resolved = await resolve_conversation_file(folder, conversation_id, file_path, variant)
    except NotFoundError:
        resolved = await resolve_script_file(
            db, context, folder, conversation_id, file_path, variant
        )
    headers = {"Cache-Control": NO_STORE}
    if resolved.download_name:
        headers["X-Content-Type-Options"] = "nosniff"
    return ConversationFileResponse(
        resolved.path,
        context=context,
        conversation_id=conversation_id,
        media_type=resolved.media_type,
        filename=resolved.download_name,
        headers=headers,
    )
