from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.artifact_scope import readable_artifact_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.error_codes import file_not_found
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.message_attachment import MessageAttachment
from app.services.artifacts.library import _decode_library_cursor
from app.services.artifacts.summary import _summary_from_artifact


async def list_attachments(
    db: AsyncSession, context: OrgContext, q: str, cursor: str | None, limit: int
) -> dict:
    await require_private_actor(db, context)
    file = MessageAttachment
    stmt = (
        select(file, Conversation.title)
        .join(Conversation, Conversation.id == file.conversation_id)
        .where(
            private_scope_predicate(file, context),
            private_scope_predicate(Conversation, context),
            Conversation.source == "ui",
        )
    )
    if q.strip():
        stmt = stmt.where(
            or_(
                file.filename.icontains(q.strip(), autoescape=True),
                Conversation.title.icontains(q.strip(), autoescape=True),
            )
        )
    if cursor is not None:
        after = _decode_library_cursor(cursor)
        if not after or not after[1]:
            raise HTTPException(422, "Invalid cursor")
        stmt = stmt.where(
            or_(file.created_at < after[0], and_(file.created_at == after[0], file.id < after[1]))
        )
    rows = (
        await db.execute(stmt.order_by(file.created_at.desc(), file.id.desc()).limit(limit + 1))
    ).all()
    items = [
        {
            "id": f.id,
            "filename": f.filename,
            "mime_type": f.mime_type,
            "size_bytes": f.size_bytes,
            "conversation_id": f.conversation_id,
            "title": title,
            "created_at": f.created_at,
        }
        for f, title in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1][0]
        next_cursor = f"{last.created_at.isoformat()}|{last.id}"
    return {"items": items, "next_cursor": next_cursor}


async def list_versions(
    db: AsyncSession, context: OrgContext, artifact_id: UUID, cursor: int | None, limit: int
) -> dict:
    await require_private_actor(db, context)
    artifact = await db.scalar(
        select(ConversationArtifact).where(
            await readable_artifact_predicate(db, context, ConversationArtifact.id == artifact_id),
            ConversationArtifact.id == artifact_id,
            ConversationArtifact.status == "ready",
        )
    )
    if not artifact:
        raise file_not_found()
    stmt = select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact.id)
    if cursor is not None:
        stmt = stmt.where(ArtifactVersion.version_number < cursor)
    rows = (
        await db.scalars(stmt.order_by(ArtifactVersion.version_number.desc()).limit(limit + 1))
    ).all()
    return {
        "items": [
            {
                "version_id": v.id,
                "version_number": v.version_number,
                "original_filename": v.original_filename,
                "mime_type": v.media_type(artifact),
                "size_bytes": v.size_bytes,
                "sha256": v.sha256,
                "created_at": v.created_at,
                "is_current": v.id == artifact.current_version_id,
            }
            for v in rows[:limit]
        ],
        "current": (await _summary_from_artifact(db, artifact)).model_dump(mode="json"),
        "read_enabled": settings.document_read_v2,
        "revisions_enabled": settings.artifact_revisions,
        "next_cursor": str(rows[limit - 1].version_number) if len(rows) > limit else None,
    }


async def run_documents(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, run_id: UUID
) -> dict:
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
    from app.services.chat.document_inputs import delivered_document_name, retry_reference
    from app.services.chat_resource_context_sources import is_textual_mime
    from app.services.document_jobs import enabled_formats
    from app.storage.document_formats import DOCUMENT_MIMES

    manifest = (run.metadata_json or {}).get("attachment_inputs", {})
    types = {
        entry["id"]: entry["mime_type"]
        for entry in manifest.get("items", [])
        if entry.get("mime_type")
    }
    fields = {
        "missing_pages",
        "job_id",
        "ref_key",
        "revision",
        "attempt",
        "status",
        "warnings",
        "retryable",
    }
    historical = {}
    omitted = {}
    for entry in (run.metadata_json or {}).get("document_evidence") or []:
        source = entry.get("ref") or {}
        if source.get("document_kind") != "artifact" or not source.get("source_id"):
            continue
        if entry.get("omitted_reason") == "budget":
            omitted[source.get("id")] = source["source_id"]
        elif not entry.get("omitted_reason"):
            historical[source.get("id")] = source["source_id"]
    verified = set()
    redundant = {}
    items = []
    for key, job in (run.metadata_json or {}).get("document_jobs", {}).items():
        ref = await retry_reference(db, context, run, key)
        if not ref:
            if key not in types and job.get("status") in {
                "ready",
                "partial",
                "ocr_ready",
                "ocr_partial",
            }:
                name = await delivered_document_name(db, context, run, key)
                if name:
                    if key in historical:
                        verified.add(historical[key])
                    saved = {k: v for k, v in job.items() if k in fields}
                    items.append({**saved, "filename": name, "retryable": False})
                    continue
                if (
                    run.source == "resume"
                    and run.is_active
                    and run.status == "running"
                    and "document_evidence" not in (run.metadata_json or {})
                    and not (run.metadata_json or {}).get("document_hold")
                ):
                    items.append({"status": "parsing", "retryable": False})
                    continue
                if key in omitted and job.get("status") == "ready":
                    redundant[len(items)] = omitted[key]
            items.append({"status": "unavailable", "retryable": False})
            continue
        item = {k: v for k, v in job.items() if k in fields}
        item["filename"] = ref["label"]
        if job.get("status") == "failed" or key in (run.metadata_json or {}).get(
            "document_hold", {}
        ):
            mime = types.get(key, "")
            supported = mime not in DOCUMENT_MIMES.values() or mime in enabled_formats().values()
            item["retryable"] = supported and (
                settings.document_read_v2
                or (is_textual_mime(mime) and "document_selection" not in ref)
            )
            if item["retryable"]:
                item["retry_reference"] = ref
        items.append(item)
    return {"items": [item for i, item in enumerate(items) if redundant.get(i) not in verified]}


async def message_evidence(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    message_id: UUID,
    citation_id: UUID | None = None,
) -> dict:
    from app.authz.conversation_run_scope import private_run_predicate
    from app.models.conversation_run import ConversationRun
    from app.services.chat.document_inputs import evidence_for_run
    from app.services.conversation_run_message_links import (
        RunMessageLinkQuery,
        list_run_message_links,
    )

    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == message_id,
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
        )
    )
    if not run:
        links = await list_run_message_links(
            db, RunMessageLinkQuery(conversation_id, context, [str(message_id)])
        )
        if not links:
            raise file_not_found()
        rid = links[0].run_id
        run = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == rid,
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
        )
    if not run:
        raise file_not_found()
    meta = run.metadata_json or {}
    records = meta.get("document_evidence", [])
    if message_id != run.id:
        records = meta.get("document_answers", {}).get(str(message_id), [])
    if citation_id:
        from app.services.chat.document_inputs import read_evidence_excerpt

        return {"excerpt": await read_evidence_excerpt(db, context, run, records, citation_id)}
    return {
        "items": await evidence_for_run(db, context, run, records, message_id),
        "unverified_citation": str(message_id) in meta.get("document_unverified", [])
        or any(item.get("unverified_citation") for item in records),
    }
