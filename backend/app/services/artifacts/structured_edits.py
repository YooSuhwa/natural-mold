"""Server-side, revision-bound editing of typed document targets."""

import asyncio
import hashlib
import json
import uuid
from datetime import timedelta

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.authz.org_context import OrgContext
from app.models.conversation_artifact import ArtifactProposal, ConversationArtifact
from app.schemas.document_editing import MAX_EDIT_BYTES, EditorInput, Sha256
from app.services.artifacts import (
    document_engine,
    document_order,
    file_proposals,
    hangul,
    office_fields,
    proposals,
    slide_text,
)


class FieldEdit(EditorInput):
    index: int = Field(ge=0, lt=10000)
    before: str = Field(max_length=1000)
    png: str | None = Field(default=None, max_length=699052)
    after: str = Field(max_length=1000, pattern=r"^[^\x00-\x1f]*$")


class Request(EditorInput):
    base_version_id: uuid.UUID
    base_sha256: Sha256
    request_id: uuid.UUID
    changes: list[FieldEdit] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique(self):
        if sum(c.png is not None for c in self.changes) > 1:
            raise ValueError("한 번에 그림 하나만 교체할 수 있습니다.")
        if len({c.index for c in self.changes}) != len(self.changes) or any(
            c.before == c.after for c in self.changes
        ):
            raise ValueError("수정할 위치와 내용을 확인해 주세요.")
        return self


def edit_limit(ext: str | None) -> int:
    return MAX_EDIT_BYTES if ext in {"hwpx", "pptx", "docx", "xlsx"} else 4 * 1024**2


def engine(artifact: ConversationArtifact, *, version_size: int | None = None) -> str:
    ext = artifact.extension or ""
    if ext not in {"hwpx", "docx", "pptx", "xlsx", "pdf"} or not document_engine.enabled(ext):
        raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
    size = artifact.size_bytes if version_size is None else version_size
    if size > edit_limit(ext):
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    return document_engine.image(ext)


async def get_fields(data: bytes, ext: str) -> list[dict]:
    if ext == "pdf":
        if not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
        items = json.loads(await document_engine.run("fields", "pdf", "pdf", data))
        if not items:
            raise HTTPException(422, "PDF_NO_TEXT")
        return items
    if ext == "hwpx":
        return await hangul.targets(data)
    return await asyncio.to_thread(office_fields.fields, data, ext)


async def read(artifact: ConversationArtifact, data: bytes) -> list[dict]:
    try:
        fields = await get_fields(data, artifact.extension or "")
        limit = 2000 if artifact.extension == "hwpx" else 500
        if len(fields) > limit or not fields:
            raise ValueError("Unsupported targets")
        return fields
    except (ValueError, IndexError, KeyError) as exc:
        raise HTTPException(422, "UNSUPPORTED_DOCUMENT") from exc


async def targets(
    db: AsyncSession,
    context: OrgContext,
    artifact_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    include_sheet_context: bool = False,
) -> dict:
    item = await proposals.source(db, context, artifact_id)
    engine(item)
    base = await file_proposals.read_base(db, item, version_id, item.sha256)
    result = await inspect_bytes(item, base, include_sheet_context=include_sheet_context)
    return {"version_id": version_id, "sha256": item.sha256, **result}


async def inspect_bytes(
    item: ConversationArtifact, base: bytes, *, include_sheet_context: bool
) -> dict:
    result: dict = {"fields": await read(item, base)}
    if include_sheet_context and item.extension == "xlsx":
        result["read_only"] = await asyncio.to_thread(office_fields.sheet_context, base)
    return result


async def apply(artifact: ConversationArtifact, data: bytes, body: Request) -> bytes:
    indexed = {f["index"]: f for f in await read(artifact, data)}
    check_layout = False
    for change in body.changes:
        field = indexed.get(change.index)
        if field is None or field["value"] != change.before:
            raise HTTPException(409, "TARGET_CHANGED")
        if (field["kind"] == "picture") != (change.png is not None):
            raise HTTPException(422, "INVALID_PICTURE")
        if field["kind"] == "number" and not office_fields.INTEGER.fullmatch(change.after):
            raise HTTPException(422, "INVALID_NUMBER")
        label = field.get("role") == "caption"
        if field.get("role") == "body":
            check_layout = True
        if field["kind"] == "paragraph" and (
            not change.after.strip()
            or change.after.strip() != change.after
            or len(change.after) > field["limit"]
        ):
            raise HTTPException(422, "INVALID_REPORT_PARAGRAPH")
        if "cell_paragraph" in field and not change.after.strip():
            raise HTTPException(422, "CELL_TOO_LONG")
        if (label or "cell_paragraph" in field) and len(change.after) > len(change.before):
            check_layout = True
        if field["kind"] == "cell" and len(change.after) > 45:
            raise HTTPException(422, "CELL_TOO_LONG")
    changes = [c.model_dump(exclude_none=True) for c in body.changes]
    ext = artifact.extension or ""
    try:
        if ext == "pdf":
            if any(c.after != "highlight" for c in body.changes):
                raise ValueError("Only highlight is supported")
            result = await document_engine.run("edit", ext, ext, data, changes=changes)
            if not result.startswith(data):
                raise ValueError("PDF source changed")
            return result
        if ext in {"docx", "pptx", "xlsx"}:
            edits = [{**indexed[c.index], **c.model_dump()} for c in body.changes]
            if ext == "xlsx":
                if indexed.get(0, {}).get("kind") == "total":
                    from app.services.document_studio import workbook

                    return await asyncio.to_thread(workbook.edit, data, edits)
                result = await document_engine.run("edit", ext, ext, data, changes=edits)
                return await asyncio.to_thread(office_fields.verify_sheet, data, result, edits)
            result = await asyncio.to_thread(office_fields.replace_runs, data, ext, edits)
            if await document_engine.run("check", ext, ext, result) != result:
                raise ValueError("Unexpected result")
            return result
        for change in changes:
            field = indexed[change["index"]]
            if "cell_paragraph" in field:
                change.update(
                    cell_index=field["cell_index"],
                    cell_paragraph=field["cell_paragraph"],
                    page=field["page"],
                )
            elif field["kind"] == "alignment":
                change.update(kind="alignment", table=field["table"])
            elif field["kind"] == "paragraph":
                change.update(kind="paragraph", paragraph=field["paragraph"], page=field["page"])
                if field.get("role") in {"caption", "body"}:
                    change.update(role=field["role"])
                if "run_index" in field:
                    change["run_index"] = field["run_index"]
        changes = await asyncio.to_thread(hangul.with_styles, data, changes)
        action = "checked_edit" if check_layout else "edit"
        after = await document_engine.run(action, "hwpx", "hwpx", data, changes=changes)
        await asyncio.to_thread(hangul.check_edit, data, after, changes)
    except slide_text.SlideTextOverflow as exc:
        raise HTTPException(422, "SLIDE_TEXT_OVERFLOW") from exc
    except (ValueError, IndexError, KeyError) as exc:
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED") from exc
    return after


async def apply_order(
    item: ConversationArtifact, before: bytes, order: document_order.Sort
) -> bytes:
    if item.extension != "hwpx":
        raise HTTPException(422, "UNSUPPORTED_DOCUMENT")
    try:
        fields = await read(item, before)
        hangul.require_plain_grid(before, order.table, fields)
        changes = document_order.changes(fields, **order.model_dump())
        if not changes:
            raise HTTPException(409, "ALREADY_SORTED")
        result = await document_engine.run("edit", "hwpx", "hwpx", before, changes=changes)
        await asyncio.to_thread(hangul.check_edit, before, result, changes)
        updated = await read(item, result)
        if document_order.changes(updated, **order.model_dump()):
            raise ValueError("Sort failed")
        return result
    except (KeyError, ValueError, IndexError) as exc:
        raise HTTPException(422, "UNSUPPORTED_TABLE") from exc


async def stage(
    db: AsyncSession,
    context: OrgContext,
    artifact_id: uuid.UUID,
    body: Request | document_order.Request,
) -> dict:
    fingerprint = hashlib.sha256(body.model_dump_json(exclude_none=True).encode()).hexdigest()
    item = await proposals.source(db, context, artifact_id)
    target_id = item.conversation_id
    build = engine(item)
    result = None
    for lock in (False, True):
        await proposals.destination(db, context, target_id, lock=lock)
        if lock:
            item = await proposals.source(db, context, artifact_id, lock=True)
        prior = await db.scalar(
            select(ArtifactProposal)
            .options(undefer(ArtifactProposal.preview))
            .where(
                ArtifactProposal.target_id == target_id,
                ArtifactProposal.request_id == body.request_id,
            )
        )
        if prior:
            if prior.artifact_id != artifact_id or prior.request_hash != fingerprint:
                raise HTTPException(409, "REQUEST_CONFLICT")
            proposals.check_active(prior)
            return proposals.describe(prior)
        if item.conversation_id != target_id or engine(item) != build:
            raise HTTPException(409, "TARGET_CHANGED")
        before = await file_proposals.read_base(db, item, body.base_version_id, body.base_sha256)
        if not lock:
            result = (
                await apply_order(item, before, body.sort)
                if isinstance(body, document_order.Request)
                else await apply(item, before, body)
            )
    if not result or len(result) > edit_limit(item.extension):
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED")
    row = ArtifactProposal(
        artifact_id=artifact_id,
        target_id=target_id,
        mode="edit",
        request_id=body.request_id,
        base_version_id=body.base_version_id,
        request_hash=fingerprint,
        digest=hashlib.sha256(result).hexdigest(),
        preview=result,
        validation={
            "operation": "field_edit",
            "engine_build": build,
            "base_sha256": body.base_sha256,
            "source_version_id": str(body.base_version_id),
            **(
                {"sort": body.sort.model_dump()}
                if isinstance(body, document_order.Request)
                else {"indices": [c.index for c in body.changes]}
            ),
        },
        expires_at=proposals.now() + timedelta(hours=2),
    )
    db.add(row)
    await db.flush()
    response = proposals.describe(row)
    await db.commit()
    return response
