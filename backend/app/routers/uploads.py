"""File upload router — backs P1-7 chat attachments.

Single endpoint:
- POST /api/uploads (multipart) → ``UploadResponse`` with the public URL.
- GET  /api/uploads/{id} → serves the file inline so the frontend can render
  previews via ``<img src=…>`` / ``<a href=…>``.

Files are stored on local disk under ``settings.upload_dir`` keyed by UUID, in
the uploader's company folder ``tenants/<tenant_id>/`` (I-08); a row whose path
names another company reads as 404. S3 migration would only swap the storage
backend, not the API shape.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import load_private_attachment
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import file_not_found
from app.models.message_attachment import MessageAttachment
from app.schemas.artifact import ArtifactTextContent
from app.schemas.document_editing import EDITOR_PROTOCOL
from app.schemas.upload import UploadResponse
from app.services.artifacts import (
    conversions,
    document_engine,
    document_output,
    edit_sessions,
    hangul,
    office_generation,
)
from app.services.artifacts.working_copies import WorkingCopyRequest, create_working_copy
from app.services.document_jobs import (
    DOCUMENT_MIMES,
    MAX_WORKER_BYTES,
    document_mime,
    enabled_formats,
    ocr_available,
    worker_available,
)
from app.services.hangul_preview import hangul_preview
from app.storage.paths import TENANTS_DIR, ForeignTenantPathError, upload_file_path

logger = logging.getLogger(__name__)

router = APIRouter(tags=["uploads"])

_ALLOWED_PREFIXES = ("image/", "text/")
_ALLOWED_EXACT = {"application/pdf", "application/json"}


def _is_allowed(mime: str) -> bool:
    if any(mime.startswith(p) for p in _ALLOWED_PREFIXES):
        return True
    return mime in _ALLOWED_EXACT


def _normalize_mime(mime: str) -> str:
    """Lowercased base mime with ``; params`` stripped — for security/type
    comparisons, since the client-supplied mime varies in case and params."""

    return mime.split(";", 1)[0].strip().lower()


def _is_inline_safe(mime: str) -> bool:
    """Whether an upload may be served ``inline`` without XSS risk: only PDF and
    raster images. SVG is scriptable, so it (and everything else) is download-only."""

    base = _normalize_mime(mime)
    return base == "application/pdf" or (base.startswith("image/") and base != "image/svg+xml")


def _is_textual_mime(mime: str) -> bool:
    base = _normalize_mime(mime)
    return base.startswith("text/") or base == "application/json"


def _ensure_dir(tenant_id: uuid.UUID) -> Path:
    base = Path(settings.upload_dir) / TENANTS_DIR / str(tenant_id)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _write_upload_file(storage_path: Path, contents: bytes) -> str:
    storage_path.parent.mkdir(parents=True, exist_ok=True)
    storage_path.write_bytes(contents)
    return hashlib.sha256(contents).hexdigest()


def _safe_extension(filename: str) -> str:
    """Return a sanitized extension (with leading dot) or empty string."""

    suffix = Path(filename).suffix
    cleaned = "".join(c for c in suffix if c.isalnum() or c == ".")
    return cleaned[:9]


def _read_file_prefix(path: Path, n: int) -> bytes:
    with path.open("rb") as fh:
        return fh.read(n)


async def _get_owned_attachment(
    db: AsyncSession, upload_id: uuid.UUID, context: OrgContext
) -> MessageAttachment:
    """Fetch an upload the caller owns, else 404.

    Missing row and foreign-owned row collapse to the same 404 so the endpoint
    can't probe which upload ids exist (enumeration-oracle uniformity).
    """
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    row = await load_private_attachment(db, upload_id, context)
    if row is None:
        raise file_not_found()
    return row


def _attachment_path(row: MessageAttachment) -> Path:
    try:
        return upload_file_path(row.storage_path, row.tenant_id)
    except ForeignTenantPathError:
        raise file_not_found() from None


@router.post("/api/uploads", response_model=UploadResponse, status_code=201)
@authz_policy(PRIVATE("message_attachments"))
async def create_upload(
    moldy_conversation_id: Annotated[uuid.UUID | None, Form()] = None,
    moldy_access_revision: Annotated[str | None, Form(pattern=r"^[a-f0-9]{64}$")] = None,
    file: UploadFile = File(...),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> MessageAttachment:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    if moldy_access_revision and not moldy_conversation_id:
        raise HTTPException(422, "A main conversation is required")
    if moldy_conversation_id:
        from app.services.moldy_access_run import require_upload

        await require_upload(
            db, context, moldy_conversation_id, user.login_session_id, moldy_access_revision
        )
    mime = file.content_type or "application/octet-stream"
    contents = await file.read(settings.upload_max_bytes + 1)
    if len(contents) > settings.upload_max_bytes:
        raise HTTPException(status_code=413, detail="file exceeds max size")
    try:
        mime = await asyncio.to_thread(document_mime, file.filename or "", mime, contents)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid document") from exc
    if mime in enabled_formats().values() and len(contents) > MAX_WORKER_BYTES:
        raise HTTPException(status_code=413, detail="document exceeds reader limit")
    if not _is_allowed(mime) and not (
        mime in enabled_formats().values() and await asyncio.to_thread(worker_available)
    ):
        raise HTTPException(
            status_code=422,
            detail=f"unsupported mime type: {mime}",
        )

    upload_id = uuid.uuid4()
    base = await asyncio.to_thread(_ensure_dir, context.tenant_id)
    ext = _safe_extension(file.filename or "")
    storage_path = base / f"{upload_id}{ext}"
    content_sha256 = await asyncio.to_thread(_write_upload_file, storage_path, contents)

    row = MessageAttachment(
        id=upload_id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        filename=file.filename or storage_path.name,
        mime_type=mime,
        size_bytes=len(contents),
        content_sha256=content_sha256,
        storage_path=str(storage_path),
        url=f"/api/uploads/{upload_id}",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@router.get("/api/uploads/{upload_id}")
@authz_policy(PRIVATE("message_attachments", param="upload_id"))
async def get_upload(
    upload_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> FileResponse:
    """Serve the stored file inline — used by the frontend preview cards.

    Auth + ownership guarded (Phase 0): only the uploader may fetch. The
    browser sends the session cookie on same-origin ``<img src>`` / ``<a href>``
    requests, so previews keep working. A missing row and a row owned by
    someone else collapse to the **same 404** so the endpoint can't be used to
    probe which upload ids exist (enumeration-oracle uniformity — see
    project conventions on 404/403 parity).
    """

    row = await _get_owned_attachment(db, upload_id, context)
    path = _attachment_path(row)
    exists = await asyncio.to_thread(path.is_file)
    if not exists:
        raise file_not_found()
    inline_ok = _is_inline_safe(row.mime_type)
    return FileResponse(
        path,
        media_type=row.mime_type,
        filename=row.filename,
        content_disposition_type="inline" if inline_ok else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/api/uploads/{upload_id}/content", response_model=ArtifactTextContent)
@authz_policy(PRIVATE("message_attachments", param="upload_id"))
async def get_upload_content(
    upload_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> ArtifactTextContent:
    """Return an authorized plain text preview of an upload."""
    row = await _get_owned_attachment(db, upload_id, context)
    path = _attachment_path(row)
    max_bytes = settings.artifact_preview_max_text_bytes
    partial = False
    if row.mime_type in DOCUMENT_MIMES.values():
        if row.mime_type not in enabled_formats().values():
            raise HTTPException(503, "DOCUMENT_FORMAT_DISABLED")
        digest = row.content_sha256
        data, partial = await hangul_preview(path, row.filename, row.mime_type, digest)
        row = await _get_owned_attachment(db, upload_id, context)
        if row.content_sha256 != digest or _attachment_path(row) != path:
            raise file_not_found()
    elif _is_textual_mime(row.mime_type) and await asyncio.to_thread(path.is_file):
        data = await asyncio.to_thread(_read_file_prefix, path, max_bytes + 1)
    else:
        raise file_not_found()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"
    return ArtifactTextContent.from_prefix(
        data,
        max_bytes,
        partial=partial,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
    )


@router.get("/api/documents/capabilities")
@authz_policy(PRIVATE("message_attachments"))
async def document_capabilities(context: OrgContext = Depends(get_org_context)) -> dict:
    formats = enabled_formats() if await asyncio.to_thread(worker_available) else {}
    capabilities: dict = {
        "formats": formats,
        "read_v2": settings.document_read_v2,
        "revisions": settings.artifact_revisions,
        "range_tools": settings.document_range_tools,
        "max_bytes": settings.upload_max_bytes,
        "document_max_bytes": min(settings.upload_max_bytes, MAX_WORKER_BYTES),
        "ocr": await asyncio.to_thread(ocr_available),
    }
    if settings.document_editor_enabled and settings.artifact_revisions:
        kinds = ("docx", "hwpx", "print")
        checks = await asyncio.gather(*(document_engine.available(kind) for kind in kinds))
        ready = {document_engine.image(k) for k, ok in zip(kinds, checks, strict=True) if ok}
        editors = {
            ext: editor
            for ext, editor in edit_sessions.capabilities().items()
            if ext in edit_sessions.TEXT_FORMATS or document_engine.image(ext) in ready
        }
        capabilities.update(editor_protocol=EDITOR_PROTOCOL, editors=editors)
        generation = [ext for ext in ("docx", "pptx", "xlsx", "hwpx") if ext in editors]
        if generation:
            capabilities["generation"] = generation
        capabilities["charts"] = {
            "xlsx": "xlsx" in editors and settings.document_sheet_charts_enabled,
            "pptx": "pptx" in editors and settings.document_slide_charts_enabled,
        }
        routes = {}
        for ext in conversions.SOURCES:
            targets = [
                target
                for target in conversions.targets(ext)
                if set(conversions.engine_id(ext, target).split("+")) <= ready
            ]
            if targets:
                routes[ext] = targets
        capabilities["conversions"] = routes
    return capabilities


@router.post("/api/documents/working-copies", status_code=201)
@authz_policy(PRIVATE("message_attachments"))
async def working_copies(
    body: WorkingCopyRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    result, created = await create_working_copy(db, context, body)
    response.status_code = 201 if created else 200
    return result


@router.get("/api/uploads/{upload_id}/metadata", response_model=UploadResponse)
@authz_policy(PRIVATE("message_attachments", param="upload_id"))
async def attachment_metadata(
    upload_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> MessageAttachment:
    return await _get_owned_attachment(db, upload_id, context)


@router.post("/api/documents/generate-office", status_code=201)
@authz_policy(PRIVATE("conversations"))
async def generate_office(
    body: office_generation.OfficeRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    result, created = await office_generation.generate(db, context, body)
    response.status_code = 201 if created else 200
    return result


@router.post("/api/documents/generate-hwpx", status_code=201)
@authz_policy(PRIVATE("conversations"))
async def generate_hwpx(
    body: hangul.HangulRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    result, created = await hangul.generate(db, context, body)
    response.status_code = 201 if created else 200
    return result


@router.post("/api/documents/convert", status_code=201)
@authz_policy(PRIVATE("conversations"))
async def convert_document(
    body: conversions.Conversion,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    result, created = await conversions.convert(db, context, body)
    response.status_code = 201 if created else 200
    return result


@router.post("/api/documents/convert/cancel")
@authz_policy(PRIVATE("conversations"))
async def cancel_document_conversion(
    body: document_output.OutputRequest,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    return {"canceled": await conversions.cancel(db, context, body)}
