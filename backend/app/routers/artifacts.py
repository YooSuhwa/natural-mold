from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.dependencies import get_db, get_org_context, owned_conversation, verify_csrf
from app.error_codes import file_not_found
from app.models.conversation import Conversation
from app.schemas.artifact import (
    ArtifactFavoriteUpdate,
    ArtifactLibraryPage,
    ArtifactLibraryStats,
    ArtifactSummary,
)
from app.schemas.document_editing import DirectEdit
from app.services import artifact_service, documents
from app.services.artifact_service import ArtifactNotFoundError, is_text_preview_artifact
from app.services.artifacts import (
    conversions,
    edit_sessions,
    file_proposals,
    proposals,
    structured_edits,
    working_document,
)
from app.services.artifacts.content import hwpx_preview
from app.services.artifacts.library import _get_owned_artifact_with_version
from app.services.artifacts.summary import _summary_from_artifact_with_version
from app.services.documents import list_attachments, list_versions
from app.services.goal_sandbox_file_reads import ConversationFileResponse, hold_goal_sandbox_reads

router = APIRouter(tags=["artifacts"])


@router.get(
    "/api/conversations/{conversation_id}/artifacts",
    response_model=list[ArtifactSummary],
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_conversation_artifacts(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await artifact_service.list_conversation_artifacts(
        db,
        context=context,
        conversation_id=conversation_id,
    )


@router.get(
    "/api/conversations/{conversation_id}/artifacts/{artifact_id}",
    response_model=ArtifactSummary,
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_artifact(
    conversation_id: uuid.UUID,
    artifact_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    try:
        return await artifact_service.get_conversation_artifact_summary(
            db,
            context=context,
            conversation_id=conversation_id,
            artifact_id=artifact_id,
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.get(
    "/api/conversations/{conversation_id}/artifacts/{artifact_id}/content",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_artifact_content(
    conversation_id: uuid.UUID,
    artifact_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    full_text: bool = False,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    render_hwpx: bool = False,
):
    return await _artifact_content(
        db, context, artifact_id, version_id, full_text, conversation_id, render_hwpx=render_hwpx
    )


async def _artifact_content(
    db: AsyncSession,
    context: OrgContext,
    artifact_id: uuid.UUID,
    version_id: uuid.UUID | None,
    full_text: bool,
    conversation_id: uuid.UUID | None = None,
    *,
    render_hwpx: bool = False,
):
    try:
        artifact, version = await _get_owned_artifact_with_version(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version_id,
            conversation_id=conversation_id,
        )
        summary = _summary_from_artifact_with_version(artifact, version)
        is_text = is_text_preview_artifact(summary)
        if full_text and not is_text:
            raise file_not_found()
        if is_text and not full_text:
            async with hold_goal_sandbox_reads(context, summary.conversation_id):
                return await artifact_service.read_artifact_text_content(
                    db,
                    context=context,
                    artifact_id=artifact_id,
                    version_id=version.id,
                    conversation_id=conversation_id,
                )
        _artifact, _version, path = await artifact_service.get_artifact_download_path(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version.id,
            conversation_id=conversation_id,
        )
        if render_hwpx:
            preview = await hwpx_preview(context, summary, path, version.object_key)
            if preview is not None:
                return preview
        headers = {"Cache-Control": "private, no-store"}
        if full_text:
            headers["X-Content-Type-Options"] = "nosniff"
        return ConversationFileResponse(
            path,
            context=context,
            conversation_id=summary.conversation_id,
            media_type="text/plain" if full_text else summary.mime_type,
            filename=version.original_filename if full_text else None,
            headers=headers,
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.get(
    "/api/conversations/{conversation_id}/artifacts/{artifact_id}/download",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def download_conversation_artifact(
    conversation_id: uuid.UUID,
    artifact_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    try:
        artifact, version, path = await artifact_service.get_artifact_download_path(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version_id,
            conversation_id=conversation_id,
        )
        await artifact_service.record_artifact_download(
            db,
            context=context,
            artifact_id=artifact_id,
        )
        await db.commit()
        return ConversationFileResponse(
            path,
            context=context,
            conversation_id=artifact.conversation_id,
            filename=version.original_filename,
            media_type=version.media_type(artifact),
            headers={"Cache-Control": "private, no-store"},
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.delete(
    "/api/conversations/{conversation_id}/artifacts/{artifact_id}",
    status_code=204,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def delete_conversation_artifact(
    conversation_id: uuid.UUID,
    artifact_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _conv: Conversation = Depends(owned_conversation),
):
    try:
        await artifact_service.delete_artifact(
            db,
            context=context,
            artifact_id=artifact_id,
            conversation_id=conversation_id,
        )
        await db.commit()
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.get("/api/artifacts", response_model=ArtifactLibraryPage)
@authz_policy(PRIVATE("conversation_artifacts"))
async def list_artifact_library(
    q: str | None = Query(None),
    agent_id: uuid.UUID | None = Query(None),
    conversation_id: uuid.UUID | None = Query(None),
    kind: str | None = Query(None),
    favorite: bool | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    cursor: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await artifact_service.list_library_artifacts(
        db,
        context=context,
        q=q,
        agent_id=agent_id,
        conversation_id=conversation_id,
        kind=kind,
        favorite=favorite,
        limit=limit,
        cursor=cursor,
    )


@router.get("/api/artifacts/stats", response_model=ArtifactLibraryStats)
@authz_policy(PRIVATE("conversation_artifacts"))
async def get_artifact_library_stats(
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await artifact_service.get_library_stats(db, context=context)


@router.get("/api/artifacts/recent", response_model=list[ArtifactSummary])
@authz_policy(PRIVATE("conversation_artifacts"))
async def list_recent_artifacts(
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await artifact_service.list_recent_artifacts(db, context=context, limit=limit)


@router.patch("/api/artifacts/{artifact_id}", response_model=ArtifactSummary)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def update_artifact(
    artifact_id: uuid.UUID,
    data: ArtifactFavoriteUpdate,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    try:
        summary = await artifact_service.set_artifact_favorite(
            db,
            context=context,
            artifact_id=artifact_id,
            is_favorite=data.is_favorite,
        )
        await db.commit()
        return summary
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.post("/api/artifacts/{artifact_id}/opened", response_model=ArtifactSummary)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def record_artifact_opened(
    artifact_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    try:
        summary = await artifact_service.record_artifact_opened(
            db,
            context=context,
            artifact_id=artifact_id,
        )
        await db.commit()
        return summary
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.get("/api/artifacts/{artifact_id}/content")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def get_artifact_library_content(
    artifact_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    full_text: bool = False,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    render_hwpx: bool = False,
):
    return await _artifact_content(
        db, context, artifact_id, version_id, full_text, render_hwpx=render_hwpx
    )


@router.get("/api/artifacts/{artifact_id}/download")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def download_artifact_library_item(
    artifact_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    try:
        artifact, version, path = await artifact_service.get_artifact_download_path(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version_id,
        )
        await artifact_service.record_artifact_download(
            db,
            context=context,
            artifact_id=artifact_id,
        )
        await db.commit()
        return ConversationFileResponse(
            path,
            context=context,
            conversation_id=artifact.conversation_id,
            filename=version.original_filename,
            media_type=version.media_type(artifact),
            headers={"Cache-Control": "private, no-store"},
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


@router.get("/api/documents/attachments")
@authz_policy(PRIVATE("message_attachments"))
async def search_attachments(
    q: str = Query("", max_length=255),
    cursor: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    return await list_attachments(db, context, q, cursor, limit)


@router.get("/api/artifacts/{artifact_id}/versions")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def artifact_versions(
    artifact_id: uuid.UUID,
    cursor: int | None = Query(None, ge=1, le=2147483647),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    return await list_versions(db, context, artifact_id, cursor, limit)


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}/documents",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def run_documents(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    return await documents.run_documents(db, context, conversation_id, run_id)


@router.get(
    "/api/conversations/{conversation_id}/messages/{message_id}/evidence",
    response_model=dict,
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def message_evidence(
    conversation_id: uuid.UUID,
    message_id: str,
    citation_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict | Response:
    from app.agent_runtime.message_utils import parse_msg_id

    payload = await documents.message_evidence(
        db, context, conversation_id, parse_msg_id(message_id, conversation_id, 0), citation_id
    )
    if citation_id:
        return Response(
            content=payload["excerpt"],
            media_type="text/plain",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    return payload


@router.get("/api/artifacts/{artifact_id}/versions/{version_id}/fields")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def editable_version_fields(
    artifact_id: uuid.UUID,
    version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    return await proposals.editable_fields(db, context, artifact_id, version_id)


@router.post("/api/artifacts/{artifact_id}/proposals", status_code=202)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def propose_version(
    artifact_id: uuid.UUID,
    body: proposals.ProposalRequest,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    return await proposals.propose(db, context, artifact_id, body)


@router.get("/api/artifacts/{artifact_id}/proposals/{proposal_id}")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def get_proposal(
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    row, _, _ = await proposals.lookup(db, context, artifact_id, proposal_id)
    return proposals.describe(row)


@router.get("/api/artifacts/{artifact_id}/proposals/{proposal_id}/preview")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def proposal_preview(
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Response:
    row, artifact, _ = await proposals.lookup(db, context, artifact_id, proposal_id)
    if row.preview is None:
        raise file_not_found()
    return Response(
        content=row.preview,
        media_type=conversions.MIMES.get(
            (row.validation or {}).get("target_format", "docx"), "application/octet-stream"
        )
        if row.mode == "convert"
        else artifact.mime_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "attachment",
        },
    )


@router.post("/api/artifacts/{artifact_id}/proposals/{proposal_id}/commit", status_code=201)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def commit_proposal(
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: proposals.Confirmation,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    result, created = await proposals.confirm(db, context, artifact_id, proposal_id, body)
    response.status_code = 201 if created else 200
    return result


@router.delete("/api/artifacts/{artifact_id}/proposals/{proposal_id}", status_code=204)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def cancel_proposal(
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    row, artifact, _ = await proposals.lookup(db, context, artifact_id, proposal_id, lock=True)
    await proposals.cancel(db, row, artifact)
    return Response(status_code=204)


@router.post("/api/artifacts/{artifact_id}/edit-sessions", status_code=201)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def create_edit_session(
    artifact_id: uuid.UUID,
    body: edit_sessions.OpenSession,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    return await edit_sessions.open_session(db, context, artifact_id, body)


@router.delete("/api/artifacts/{artifact_id}/edit-sessions/{session_id}", status_code=204)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def close_edit_session(
    artifact_id: uuid.UUID,
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    await edit_sessions.close_session(db, context, artifact_id, session_id)
    return Response(status_code=204)


@router.post(
    "/api/artifacts/{artifact_id}/file-proposals",
    status_code=202,
    responses={200: {"description": "Unchanged"}},
)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def propose_file_change(
    artifact_id: uuid.UUID,
    response: Response,
    file: UploadFile,
    meta: str = Form(max_length=2048),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    try:
        request = DirectEdit.model_validate_json(meta)
    except ValidationError:
        raise HTTPException(422, "INVALID_EDIT") from None
    result = await file_proposals.propose_file(
        db, context, artifact_id, request, await file.read(edit_sessions.TEXT_LIMIT + 1)
    )
    if result["status"] == "unchanged":
        response.status_code = 200
    return result


@router.get(
    "/api/conversations/{conversation_id}/working-document",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_working_document(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    return await working_document.describe(db, context, conversation_id)


@router.put("/api/conversations/{conversation_id}/working-document")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def bind_working_document(
    conversation_id: uuid.UUID,
    body: working_document.Bind,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _conv: Conversation = Depends(owned_conversation),
) -> dict:
    return await working_document.change(
        db, context, conversation_id, body.expected_generation, body
    )


@router.delete("/api/conversations/{conversation_id}/working-document")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def clear_working_document(
    conversation_id: uuid.UUID,
    expected_generation: int = Query(ge=0),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _conv: Conversation = Depends(owned_conversation),
) -> dict:
    return await working_document.change(db, context, conversation_id, expected_generation, None)


@router.get("/api/artifacts/{artifact_id}/versions/{version_id}/resources")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def document_images(
    artifact_id: uuid.UUID,
    version_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    from app.services.artifacts.document_resources import read_resources

    response.headers["Cache-Control"] = "private, no-store"
    return await read_resources(db, context, artifact_id, version_id)


@router.get("/api/artifacts/{artifact_id}/edit-fields")
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def edit_fields(
    artifact_id: uuid.UUID,
    version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    return await structured_edits.targets(db, context, artifact_id, version_id)


@router.post("/api/artifacts/{artifact_id}/field-proposals", status_code=202)
@authz_policy(PRIVATE("conversation_artifacts", param="artifact_id"))
async def propose_fields(
    artifact_id: uuid.UUID,
    body: structured_edits.Request,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    return await structured_edits.stage(db, context, artifact_id, body)
