from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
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
from app.services import artifact_service
from app.services.artifact_service import ArtifactNotFoundError, is_text_preview_artifact
from app.services.artifacts import proposals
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
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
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
        if is_text_preview_artifact(summary):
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
        return ConversationFileResponse(
            path,
            context=context,
            conversation_id=summary.conversation_id,
            media_type=summary.mime_type,
            headers={"Cache-Control": "private, no-store"},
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
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
):
    try:
        artifact, version = await _get_owned_artifact_with_version(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version_id,
        )
        summary = _summary_from_artifact_with_version(artifact, version)
        if is_text_preview_artifact(summary):
            async with hold_goal_sandbox_reads(context, summary.conversation_id):
                return await artifact_service.read_artifact_text_content(
                    db,
                    context=context,
                    artifact_id=artifact_id,
                    version_id=version.id,
                )
        _artifact, _version, path = await artifact_service.get_artifact_download_path(
            db,
            context=context,
            artifact_id=artifact_id,
            version_id=version.id,
        )
        return ConversationFileResponse(
            path,
            context=context,
            conversation_id=summary.conversation_id,
            media_type=summary.mime_type,
            headers={"Cache-Control": "private, no-store"},
        )
    except ArtifactNotFoundError as exc:
        raise file_not_found() from exc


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
    from sqlalchemy import select

    from app.authz.conversation_run_scope import private_run_predicate
    from app.models.conversation_run import ConversationRun

    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
        )
    )
    if not run:
        raise file_not_found()
    fields = {"job_id", "ref_key", "revision", "attempt", "status", "warnings", "retryable"}
    return {
        "items": [
            {k: v for k, v in job.items() if k in fields}
            for job in (run.metadata_json or {}).get("document_jobs", {}).values()
        ]
    }


@router.get(
    "/api/conversations/{conversation_id}/messages/{message_id}/evidence",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def message_evidence(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> dict:
    from sqlalchemy import select

    from app.authz.conversation_run_scope import private_run_predicate
    from app.models.conversation_run import ConversationRun
    from app.models.message_event import MessageEvent
    from app.services.chat.document_inputs import evidence_for_run

    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == message_id,
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
        )
    )
    if not run:
        rows = await db.execute(
            select(MessageEvent.assistant_msg_id, MessageEvent.linked_message_ids).where(
                MessageEvent.conversation_id == conversation_id
            )
        )
        matches = [rid for rid, ids in rows if str(message_id) in (ids or [])]
        if len(matches) != 1:
            raise file_not_found()
        try:
            rid = uuid.UUID(matches[0])
        except ValueError as exc:
            raise file_not_found() from exc
        run = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == rid,
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
        )
    if not run:
        raise file_not_found()
    return {"items": await evidence_for_run(db, context, run)}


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
        media_type=artifact.mime_type,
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
    row, _, _ = await proposals.lookup(db, context, artifact_id, proposal_id, lock=True)
    if row.result:
        raise HTTPException(409, "Proposal committed")
    row.preview = None
    await db.commit()
    return Response(status_code=204)
