"""Only stage edits to a single working version actually delivered to this run."""

import asyncio
import hashlib
import uuid
from datetime import timedelta

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.database import async_session, tenant_session
from app.models.conversation_artifact import ArtifactProposal
from app.models.conversation_run import ConversationRun
from app.schemas.document_editing import TextReplacement
from app.services.artifacts import edit_sessions, file_proposals, proposals, working_document


class Replacements(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changes: list[TextReplacement] = Field(min_length=1, max_length=20)


def replace_ranges(data: bytes, changes: Replacements, start: int | None, end: int | None) -> bytes:
    file_proposals.check_text(data)
    eol = "\r\n" if b"\r\n" in data else "\n"

    def encode(value: str) -> bytes:
        return value.replace("\r\n", "\n").replace("\n", eol).encode()

    low = start if start is not None else (3 if data.startswith(b"\xef\xbb\xbf") else 0)
    high = len(data) if end is None else end
    regions = []
    for change in changes.changes:
        old = encode(change.before)
        found = data.find(old, low, high)
        if found < 0 or data.find(old, found + 1, high) >= 0:
            raise ValueError("Missing or ambiguous target")
        regions.append((found, found + len(old), encode(change.value)))
    right = high
    for first, last, value in sorted(regions, reverse=True):
        if last > right:
            raise ValueError("Overlapping edits")
        data = data[:first] + value + data[last:]
        right = first
    if len(data) > edit_sessions.TEXT_LIMIT:
        raise ValueError("Result too large")
    return data


async def stage(
    db: AsyncSession,
    context: OrgContext,
    cid: uuid.UUID,
    run_id: uuid.UUID,
    version: uuid.UUID,
    changes: Replacements | None,
    output: str = "docx",
    sheet_name: str | None = None,
) -> str:
    await require_private_actor(db, context)
    branch, row = await working_document.lookup(db, context, cid, lock=True)
    manifest = await db.scalar(
        select(ConversationRun.metadata_json["attachment_inputs"]).where(
            ConversationRun.id == run_id,
            ConversationRun.is_active.is_(True),
            ConversationRun.status == "running",
            ConversationRun.conversation_id == cid,
            private_run_predicate(context),
        )
    )
    refs = (manifest or {}).get("items", [])
    if len(refs) != 1 or not row or not row.artifact_id:
        raise ValueError
    ref = refs[0]
    if (
        ref.get("working_generation") != str(row.generation)
        or ref.get("working_branch") != branch
        or ref.get("source_id") != str(row.artifact_id)
        or ref.get("id") != str(version)
        or ref.get("edit_target_id", "") != (str(row.target_id) if row.target_id else "")
    ):
        raise ValueError
    artifact = await proposals.source(db, context, row.artifact_id, lock=True)
    if changes is None:
        working_document.check_binding(artifact)
    else:
        edit_sessions.check_format(artifact)
    if await working_document.effective_version(db, row, artifact) != version:
        raise ValueError
    before = await file_proposals.read_base(db, artifact, version, ref["content_sha256"])
    if changes is None:
        from app.services.artifacts import conversions, document_resources

        if (
            row.target_id
            or not artifact.extension
            or output not in conversions.targets(artifact.extension)
            or row.policy != "follow"
        ):
            raise ValueError
        images = await document_resources.read_resources(db, context, artifact.id, version)
        engine = conversions.engine_id(artifact.extension, output)
        after = await conversions.build_with_deadline(
            artifact.extension, before, images, output, sheet_name
        )
        if engine != conversions.engine_id(artifact.extension, output):
            raise ValueError
        validation = {
            "operation": "agent_convert",
            "target_format": output,
            "filename": conversions.result_name(artifact.display_name, output, sheet_name),
            **({"sheet_name": sheet_name} if sheet_name is not None else {}),
            "engine": engine,
        }
    else:
        after = await asyncio.to_thread(
            replace_ranges, before, changes, row.selection_start, row.selection_end
        )
        validation = await asyncio.to_thread(file_proposals.validate, before, after)
        validation["operation"] = "agent_edit"
    if after == before:
        return "No changes. No version created."
    digest = hashlib.sha256(after).hexdigest()
    request = uuid.uuid5(run_id, f"{branch}/{row.generation}/{version}/{digest}")
    if changes is None:
        request = uuid.uuid5(run_id, f"convert/{branch}/{row.generation}/{version}/{output}")
        if sheet_name is not None:
            request = uuid.uuid5(request, sheet_name)
    existing = await db.scalar(
        select(ArtifactProposal)
        .options(undefer(ArtifactProposal.preview))
        .where(ArtifactProposal.target_id == cid, ArtifactProposal.request_id == request)
    )
    active = await db.scalar(
        select(ConversationRun.id)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.is_active.is_(True),
            ConversationRun.status == "running",
            ConversationRun.conversation_id == cid,
            private_run_predicate(context),
        )
        .with_for_update()
    )
    if not active:
        raise ValueError
    if existing:
        proposals.check_active(existing)
    else:
        db.add(
            ArtifactProposal(
                artifact_id=artifact.id,
                target_id=cid,
                mode="convert" if changes is None else "edit",
                request_id=request,
                base_version_id=version,
                request_hash=digest,
                digest=digest,
                preview=after,
                validation={
                    **validation,
                    "working_generation": row.generation,
                    "working_branch": branch,
                    "base_sha256": artifact.sha256,
                    "source_version_id": str(version),
                },
                expires_at=proposals.now() + timedelta(hours=2),
            )
        )
        await db.commit()
    return "Draft staged for user review in the working document. It has not been saved."


def tool_names() -> frozenset[str]:
    """The tools for working documents. The settings alone decide, not the kind of document, so
    a chat that goes on to another document keeps the same tools."""
    from app.services.artifacts import conversions

    if not settings.document_editor_enabled or not settings.artifact_revisions:
        return frozenset()
    names = {"propose_document_edit"}
    for formats in map(conversions.targets, conversions.SOURCES):
        if formats[:1] == ["docx"]:
            names.add("propose_word_conversion")
        if formats and formats != ["docx"]:
            names.add("propose_document_conversion")
    return frozenset(names)


def converter(context: OrgContext, cid: uuid.UUID, run_id: uuid.UUID, output: str = "docx"):
    async def convert(key: str, sheet_name: str | None = None) -> str:
        try:
            async with tenant_session(context, maker=async_session) as db:
                return await stage(
                    db, context, cid, run_id, uuid.UUID(key), None, output, sheet_name
                )
        except (HTTPException, ValueError, KeyError):
            return "Conversion unavailable. Select one complete, current, supported document."

    return convert


def editor(context: OrgContext, cid: uuid.UUID, run_id: uuid.UUID):
    async def propose(key: str, items: list[dict[str, str]]) -> str:
        try:
            changes = Replacements.model_validate({"changes": items})
            async with tenant_session(context, maker=async_session) as db:
                return await stage(db, context, cid, run_id, uuid.UUID(key), changes)
        except (HTTPException, ValidationError, ValueError, KeyError):
            return "Edit blocked. Ask the user to select one passage in the latest version."

    return propose
