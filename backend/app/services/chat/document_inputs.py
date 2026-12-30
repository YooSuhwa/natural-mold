from __future__ import annotations

import asyncio
import hashlib
import re
import subprocess
import uuid
from collections.abc import Collection, Mapping
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.attachment_inputs import AttachmentFile, attachment_form, attachment_ref
from app.agent_runtime.document_tools import citation
from app.authz.artifact_scope import readable_artifact_predicate
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.message_attachment import MessageAttachment
from app.schemas.chat_resource_context import ChatResourceReference, FrozenChatResourceContext
from app.services.artifact_storage import get_artifact_storage_backend
from app.services.artifacts.content import _sha256_file
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from app.storage.paths import upload_file_path

DOCUMENTS = "_moldy_runtime_documents"


def document_refs(snapshot: FrozenChatResourceContext, vision: bool | None) -> list[dict[str, str]]:
    refs = []
    for item in snapshot.resources:
        if not item.document:
            continue
        ref = attachment_ref(
            attachment_id=str(item.version_id or item.id),
            filename=item.resolved_label,
            mime_type=item.mime_type,
            form=attachment_form(item.mime_type, supports_vision=vision),
        )
        ref.update(
            document_kind=item.kind,
            source_id=str(item.id),
            content_sha256=item.content_sha256,
            source_conversation=str(item.source_conversation),
        )
        if item.annotations:
            from app.services.artifacts.annotation_scope import selection_scope

            ref["annotation_scope"] = selection_scope(item.annotations)
        if item.working_generation:
            ref["working_generation"] = str(item.working_generation)
            ref["working_branch"] = item.working_branch or ""
            ref["edit_hint"] = item.edit_hint or ""
            if item.edit_target_id:
                ref["edit_target_id"] = str(item.edit_target_id)
        if item.document_selection:
            ref["approved_block"] = item.document_selection.blocks[0]
        refs.append(ref)
    return refs


async def previous_documents(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    *,
    failed: set[str] | None = None,
) -> dict[str, dict[str, str]]:
    manifests = await db.execute(
        select(
            ConversationRun.metadata_json["attachment_inputs"],
            ConversationRun.metadata_json["document_jobs"],
            ConversationRun.metadata_json["document_hold"],
            ConversationRun.metadata_json["document_evidence"],
        )
        .where(
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
            ConversationRun.metadata_json["attachment_inputs"].as_string().is_not(None),
        )
        .order_by(ConversationRun.created_at)
    )
    prior = {}
    for manifest, jobs, held, evidence in manifests:
        if not isinstance(manifest, dict):
            continue
        delivered = (
            {
                entry["ref"].get("id")
                for entry in evidence or []
                if isinstance(entry, dict)
                and isinstance(entry.get("ref"), dict)
                and not entry.get("omitted_reason")
            }
            if failed
            else set()
        )
        for item in manifest.get("items", []):
            if not isinstance(item, dict):
                continue
            key = item["id"]
            if item.get("document_kind"):
                prior[key] = item
            if failed is not None and key in delivered and item.get("form") in {"text", "image"}:
                failed.discard(key)
            if failed is not None and item.get("form") in {"document", "pdf"}:
                state = (jobs or {}).get(key, {}).get("status")
                if state == "failed":
                    failed.add(key)
                elif state in {"ready", "partial", "ocr_ready", "ocr_partial", "ocr_unavailable"}:
                    failed.discard(key)
        if failed is not None and held:
            failed.update(held)
    return prior


def held_selection(run: ConversationRun, key: str) -> dict | None:
    meta = run.metadata_json or {}
    held = meta.get("document_hold", {}).get(key, {})
    job = meta.get("document_jobs", {}).get(key, {})
    if not held.get("block") or any(held[k] != job.get(k) for k in ("revision", "job_id")):
        return None
    return {
        "run_id": str(run.id),
        "job_id": held["job_id"],
        "revision": held["revision"],
        "blocks": [held["block"]],
    }


async def check_selection(
    db: AsyncSession, context: OrgContext, cid: uuid.UUID, ref: ChatResourceReference, digest: str
) -> None:
    choice = ref.document_selection
    if choice is None:
        return
    run = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.id == choice.run_id,
            ConversationRun.conversation_id == cid,
            private_run_predicate(context),
        )
        .execution_options(populate_existing=True)
    )
    key = str(ref.version_id or ref.id)
    if not run or held_selection(run, key) != choice.model_dump(mode="json"):
        raise ResourceContextNotFoundError()
    for item in (run.metadata_json or {}).get("attachment_inputs", {}).get("items", []):
        if (
            item.get("id") == key
            and item.get("content_sha256") == digest
            and item.get("document_kind", "file") == ref.kind
            and item.get("source_id", key) == str(ref.id)
        ):
            return
    raise ResourceContextNotFoundError()


def _document_source(run: ConversationRun, item: dict) -> dict:
    return {
        "source_id": item["id"],
        "source_conversation": str(run.conversation_id),
        "document_kind": "file",
        **item,
    }


async def delivered_document_name(
    db: AsyncSession, context: OrgContext, run: ConversationRun, key: str
) -> str | None:
    """An approval continuation may record evidence without a new attachment manifest."""
    for entry in (run.metadata_json or {}).get("document_evidence", []):
        ref = entry.get("ref") or {}
        if (
            entry.get("omitted_reason")
            or ref.get("id") != key
            or not ref.get("content_sha256")
            or not ref.get("filename")
            or not ref.get("mime_type")
        ):
            continue
        try:
            files = await resolve_documents(db, context, [_document_source(run, ref)])
        except (OSError, ValueError, ResourceContextNotFoundError):
            return None
        return files[key].filename
    return None


async def retry_reference(
    db: AsyncSession, context: OrgContext, run: ConversationRun, key: str
) -> dict | None:
    manifest = (run.metadata_json or {}).get("attachment_inputs") or {}
    for item in manifest.get("items", []):
        if item.get("id") != key or not item.get("content_sha256"):
            continue
        ref = _document_source(run, item)
        try:
            file = (await resolve_documents(db, context, [ref]))[key]
        except (OSError, ValueError, ResourceContextNotFoundError):
            return None
        result: dict = {
            "kind": ref["document_kind"],
            "id": ref["source_id"],
            "label": file.filename,
        }
        if result["kind"] == "artifact":
            result["version_id"] = key
        if selection := held_selection(run, key):
            result["document_selection"] = selection
        return result
    return None


async def resolve_documents(
    db: AsyncSession, context: OrgContext, refs: Collection[dict[str, str]]
) -> dict[str, AttachmentFile]:
    resolved = await _resolve_versions(db, context, refs)
    return {key: file for key, (file, _) in resolved.items()}


async def _resolve_versions(
    db: AsyncSession, context: OrgContext, refs: Collection[dict[str, str]]
) -> dict[str, tuple[AttachmentFile, int | None]]:
    files = {}
    if not refs:
        return files
    await require_private_actor(db, context)
    for ref in refs:
        source_id = uuid.UUID(ref["source_id"])
        cid = uuid.UUID(ref["source_conversation"])
        superseded = False
        if ref["document_kind"] == "file":
            attachment = await db.scalar(
                select(MessageAttachment)
                .join(Conversation, Conversation.id == MessageAttachment.conversation_id)
                .where(
                    MessageAttachment.id == source_id,
                    Conversation.id == cid,
                    Conversation.source == "ui",
                    private_scope_predicate(Conversation, context),
                    private_scope_predicate(MessageAttachment, context),
                )
            )
            if attachment is None:
                raise ResourceContextNotFoundError()
            path = upload_file_path(attachment.storage_path, attachment.tenant_id)
            mime = attachment.mime_type
            number = None
        else:
            pair = (
                await db.execute(
                    select(ConversationArtifact, ArtifactVersion)
                    .join(ArtifactVersion, ArtifactVersion.artifact_id == ConversationArtifact.id)
                    .where(
                        await readable_artifact_predicate(
                            db, context, ConversationArtifact.id == source_id
                        ),
                        ConversationArtifact.id == source_id,
                        ConversationArtifact.conversation_id == cid,
                        ConversationArtifact.status == "ready",
                        ArtifactVersion.id == uuid.UUID(ref["id"]),
                    )
                )
            ).one_or_none()
            if pair is None:
                raise ResourceContextNotFoundError()
            artifact, version = pair
            superseded = artifact.current_version_id not in (None, version.id)
            number = version.version_number
            path = await get_artifact_storage_backend().local_path(
                object_key=version.object_key, tenant_id=artifact.tenant_id
            )
            mime = version.media_type(artifact)
        if mime != ref["mime_type"] or await _sha256_file(path) != ref.get("content_sha256"):
            raise ResourceContextNotFoundError()
        file = AttachmentFile(
            ref["id"],
            ref["filename"],
            mime,
            path,
            ref["content_sha256"],
            superseded=superseded,
        )
        files[ref["id"]] = (file, number)
    return files


async def _available(
    db: AsyncSession, context: OrgContext, run: ConversationRun, ref: dict
) -> bool:
    available, _ = await _verify_document_source(db, context, run, ref)
    return available


async def _verify_document_source(
    db: AsyncSession, context: OrgContext, run: ConversationRun, ref: dict
) -> tuple[bool, int | None]:
    key = ref["id"]
    try:
        if ref.get("document_kind"):
            _, version = (await _resolve_versions(db, context, [ref]))[key]
            return True, version
        from app.authz.attachment_scope import load_private_attachment

        row = await load_private_attachment(db, uuid.UUID(key), context)
        if not row or row.conversation_id != run.conversation_id:
            raise ResourceContextNotFoundError()
        path = upload_file_path(row.storage_path, row.tenant_id)
        expected = ref.get("content_sha256") or row.content_sha256
        if not expected or await _sha256_file(path) != expected:
            raise ResourceContextNotFoundError()
    except (OSError, ValueError, ResourceContextNotFoundError):
        return False, None
    return True, None


async def resume_documents_available(
    db: AsyncSession,
    context: OrgContext,
    parent: ConversationRun,
    answers: Mapping[str, object],
    inherited: Mapping[str, tuple[uuid.UUID, ...]] | None = None,
) -> bool:
    from app.approvals.recording import decision_types

    approving = {
        key
        for key, value in answers.items()
        if any(choice != "reject" for choice in decision_types(value))
    }
    if not approving:
        return True
    if not await interrupted_documents_available(db, context, parent):
        return False
    owners = {owner for key in approving for owner in (inherited or {}).get(key, ())}
    for owner in owners - {parent.id}:
        run = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == owner, private_run_predicate(context)
            )
        )
        if run is None or not await interrupted_documents_available(db, context, run):
            return False
    return True


async def interrupted_documents_available(
    db: AsyncSession, context: OrgContext, run: ConversationRun
) -> bool:
    metadata = run.metadata_json or {}
    manifest = metadata.get("attachment_inputs") or {}
    refs = list(manifest.get("items", []))
    refs.extend(
        item["ref"]
        for item in metadata.get("document_evidence", [])
        if not item.get("omitted_reason")
    )
    verified = set()
    for ref in refs:
        digest = ref.get("content_sha256")
        key = (
            ref["id"],
            digest,
            ref.get("document_kind"),
            ref.get("source_id"),
            ref.get("source_conversation"),
        )
        if key not in verified and not await _available(db, context, run, ref):
            return False
        verified.add(key)
    return True


def _citation_id(run: ConversationRun, item: dict) -> str:
    return str(
        uuid.uuid5(run.id, f"{item['ref']['id']}:{item.get('page')}:{item.get('selection')}")
    )


def _excerpt_available(ref: dict) -> bool:
    from app.services.document_jobs import enabled_formats

    if not ref.get("content_sha256") or not ref.get("filename"):
        return False
    ext = Path(ref["filename"]).suffix.lower().lstrip(".")
    if ref["form"] == "document" or ext in {"xls", "xlsx"}:
        return enabled_formats().get(ext) == ref.get("mime_type")
    return True


async def read_evidence_excerpt(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    records: list[dict],
    citation_id: uuid.UUID,
) -> str:
    from app.agent_runtime.document_tools import sheet_range
    from app.error_codes import file_not_found
    from app.services.document_jobs import document_mime, parse_document

    item = next((i for i in records if _citation_id(run, i) == str(citation_id)), None)
    if (
        not item
        or not item.get("range_sha256")
        or item.get("partial")
        or item.get("omitted_reason")
    ):
        raise file_not_found()
    ref = item["ref"]
    key = ref["id"]
    selected = item["selection"]
    source = _document_source(run, ref)
    if not _excerpt_available(ref):
        raise file_not_found()
    try:
        file = (await resolve_documents(db, context, [source]))[key]
        data = await asyncio.to_thread(file.path.read_bytes)
        if hashlib.sha256(data).hexdigest() != ref["content_sha256"]:
            raise file_not_found()
        if match := re.fullmatch(r"L([1-9]\d*)–L?([1-9]\d*)", selected):
            first, last = map(int, match.groups())
            if ref["form"] == "document":
                await asyncio.to_thread(document_mime, file.filename, file.mime_type, data)
                text, _ = await parse_document(data, Path(file.filename).suffix.lower())
            else:
                text = data.decode(errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            excerpt = "\n".join(text.splitlines()[first - 1 : last])
        elif file.filename.lower().endswith((".xlsx", ".xls")) and "!" in selected:
            sheet, address = selected.rsplit("!", 1)
            excerpt = await asyncio.to_thread(sheet_range, data, sheet, address)
        else:
            raise file_not_found()
    except (
        ValueError,
        OSError,
        TimeoutError,
        subprocess.SubprocessError,
        ResourceContextNotFoundError,
    ) as exc:
        raise file_not_found() from exc
    if hashlib.sha256(excerpt.encode()).hexdigest() != item["range_sha256"] or not await _available(
        db, context, run, ref
    ):
        raise file_not_found()
    return excerpt


async def evidence_for_run(
    db: AsyncSession,
    context: OrgContext,
    run: ConversationRun,
    records: list[dict] | None = None,
    message_id: uuid.UUID | None = None,
) -> list[dict]:
    items = []
    if records is None:
        records = (run.metadata_json or {}).get("document_evidence", [])
    for item in records or []:
        ref = item["ref"]
        key = ref["id"]
        selection = item.get("selection")
        citation_id = _citation_id(run, item)
        if reason := item.get("omitted_reason"):
            items.append({"citation_id": citation_id, "omitted_reason": reason})
            continue
        available, number = (
            (False, None)
            if selection and not _excerpt_available(ref)
            else await _verify_document_source(db, context, run, ref)
        )
        if not available:
            items.append({"citation_id": citation_id, "omitted_reason": "unavailable"})
            continue
        url = f"/api/uploads/{key}"
        if ref.get("document_kind") == "artifact":
            url = f"/api/artifacts/{ref['source_id']}/download?version_id={key}"
        if selection and item.get("range_sha256") and not item["page"]:
            url = (
                f"/api/conversations/{run.conversation_id}/messages/{message_id or run.id}"
                f"/evidence?citation_id={citation_id}"
            )
        if item["page"]:
            url += f"#page={item['page']}"
        items.append(
            {
                "citation_id": citation_id,
                "label": ref["filename"] + (f" · {selection}" if selection else ""),
                "locator": item["page"],
                "form": ref["form"],
                "partial": item["partial"],
                "cited": bool(item.get("cited")),
                **({"version_number": number} if number is not None else {}),
                **({"ocr": item["ocr"]} if item.get("ocr") else {}),
                "url": url,
            }
        )
        alias = item.get("alias")
        if (
            item.get("cited")
            and not item["partial"]
            and isinstance(alias, str)
            and re.fullmatch(r"doc[1-9][0-9]{0,5}", alias)
        ):
            items[-1]["marker"] = citation(alias, item["page"], selection)
    return items
