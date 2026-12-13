"""Server-issued edit scope. An open session is not a grant to save."""

import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.models.conversation_artifact import ConversationArtifact
from app.models.document_editing import DocumentEditSession
from app.schemas.document_editing import EDITOR_PROTOCOL, EditorInput
from app.services.artifacts import document_engine, proposals

TEXT_BUILD = "text-0.14.625-1"
TEXT_LIMIT = 4 * 1024**2
TEXT_FORMATS = ("md", "markdown", "html", "htm")


class OpenSession(EditorInput):
    base_version_id: uuid.UUID
    client_protocol: int


def capabilities() -> dict:
    result = {
        ext: {
            "view": True,
            "select": True,
            "edit": True,
            "max_bytes": TEXT_LIMIT,
            "operations": ["direct_edit"],
            "conversions": [],
        }
        for ext in TEXT_FORMATS
    }

    for filetype in ("hwpx", "docx", "pptx", "xlsx", "pdf"):
        if not document_engine.enabled(filetype):
            continue
        result[filetype] = {
            "view": True,
            "select": True,
            "edit": True,
            "max_bytes": TEXT_LIMIT,
            "operations": ["field_edit"],
            "conversions": [],
        }
    return result


def check_format(artifact: ConversationArtifact) -> str:
    if not settings.document_editor_enabled or not settings.artifact_revisions:
        raise HTTPException(503, "EDITOR_DISABLED")
    if (artifact.extension or "").lower() not in TEXT_FORMATS or not artifact.mime_type.startswith(
        "text/"
    ):
        raise HTTPException(422, "UNSUPPORTED_EDIT_FORMAT")
    if artifact.size_bytes > TEXT_LIMIT:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    return TEXT_BUILD


async def open_session(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, body: OpenSession
) -> dict:
    artifact = await proposals.source(db, context, artifact_id, lock=True)
    build = check_format(artifact)
    if (
        body.client_protocol != EDITOR_PROTOCOL
        or artifact.current_version_id != body.base_version_id
    ):
        raise HTTPException(409, "EDITOR_BASE_CHANGED")
    await db.execute(
        delete(DocumentEditSession).where(
            DocumentEditSession.artifact_id == artifact.id,
            DocumentEditSession.expires_at <= proposals.now(),
        )
    )
    session = DocumentEditSession(
        artifact_id=artifact.id,
        version_id=body.base_version_id,
        engine_build=build,
        expires_at=proposals.now() + timedelta(hours=2),
    )
    db.add(session)
    await db.flush()
    result = {
        "session_id": session.id,
        "expires_at": session.expires_at.isoformat() + "Z",
        "engine_build": build,
        "operations": capabilities()[(artifact.extension or "").lower()]["operations"],
    }
    await db.commit()
    return result


async def close_session(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    await proposals.source(db, context, artifact_id)
    await db.execute(
        delete(DocumentEditSession).where(
            DocumentEditSession.artifact_id == artifact_id, DocumentEditSession.id == session_id
        )
    )
    await db.commit()
