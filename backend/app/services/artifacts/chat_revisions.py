"""Reopen a named artifact in the current private chat and verify its exact version."""

import asyncio
import json
import uuid
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.artifact_scope import private_artifact_predicate
from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactProposal, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.schemas.document_editing import EditorInput
from app.services.artifacts import (
    conversions,
    document_engine,
    document_order,
    file_proposals,
    printed_documents,
    proposals,
    structured_edits,
)

Format = Literal["xlsx", "hwpx", "pptx", "docx"]


class Update(EditorInput):
    index: int = Field(ge=0, lt=10000)
    before: str = Field(max_length=1000)
    after: str = Field(max_length=1000)


class Revision(EditorInput):
    filename: str = Field(min_length=1, max_length=255)
    version_id: uuid.UUID
    updates: list[Update] = Field(default_factory=list, max_length=20)
    sort: document_order.Sort | None = None

    @model_validator(mode="after")
    def one_operation(self):
        if bool(self.sort) == bool(self.updates):
            raise ValueError("Use updates or sort")
        return self


async def active(
    db: AsyncSession,
    ctx: OrgContext,
    cid: uuid.UUID,
    run: uuid.UUID,
    *,
    lock=False,
    inspect_only=False,
):
    await require_private_actor(db, ctx)
    side = None
    if inspect_only and not lock:
        side = await db.scalar(
            select(Conversation).where(
                Conversation.id == cid,
                private_scope_predicate(Conversation, ctx),
                Conversation.source == "side_chat",
            )
        )
    if side is None:
        await proposals.destination(db, ctx, cid, lock=lock)
    else:
        if not side.side_chat_parent_id:
            raise ValueError("Missing annotated parent")
        parent = await proposals.destination(db, ctx, side.side_chat_parent_id)
        if parent.agent_id != side.agent_id:
            raise ValueError("Invalid annotated parent")
    stmt = select(ConversationRun).where(
        ConversationRun.id == run,
        ConversationRun.conversation_id == cid,
        ConversationRun.status == "running",
        ConversationRun.is_active.is_(True),
        private_run_predicate(ctx),
    )
    if lock:
        from app.authz.execution_lock_cursor import LockClass
        from app.authz.organization_execution_locks import lock_query

        row = await lock_query(
            db, LockClass.RUN, stmt.with_for_update().execution_options(populate_existing=True)
        )
    else:
        row = await db.scalar(stmt)
    visited: set[uuid.UUID] = set()
    while row and row.id not in visited:
        if (
            row.user_id != ctx.user_id
            or row.run_source != "CHAT"
            or row.credential_subject_user_id not in (None, ctx.user_id)
        ):
            break
        if row.source != "resume":
            refs = ((row.metadata_json or {}).get("attachment_inputs") or {}).get("items", [])
            if side is not None:
                notes = _external_notes(cid, refs)
                if len(notes) != 1 or notes[0].get("source_conversation") != str(
                    side.side_chat_parent_id
                ):
                    raise ValueError("Missing annotated parent")
            return refs
        if not row.parent_run_id:
            break
        visited.add(row.id)
        row = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == row.parent_run_id,
                ConversationRun.conversation_id == cid,
                private_run_predicate(ctx),
            )
        )
    raise ValueError("Not the calling user's active chat")


def _external_notes(cid: uuid.UUID, refs: list) -> list:
    return [
        ref
        for ref in refs
        if ref.get("annotation_scope")
        and ref.get("source_conversation") != str(cid)
        and ref.get("document_kind") == "artifact"
    ]


async def find_one(
    db: AsyncSession,
    ctx: OrgContext,
    cid: uuid.UUID,
    refs: list,
    fmt: Format,
    name: str,
    *,
    verify_run: uuid.UUID | None = None,
):
    if _external_notes(cid, refs):
        raise ValueError("No unique document in this chat")
    stmt = select(ConversationArtifact).where(
        private_artifact_predicate(ctx),
        ConversationArtifact.conversation_id == cid,
        ConversationArtifact.extension == fmt,
        ConversationArtifact.current_version_id.is_not(None),
        ConversationArtifact.status == "ready",
    )
    if name:
        stmt = stmt.where(ConversationArtifact.display_name == name)
    candidates = (await db.scalars(stmt.limit(21))).all()
    ids = {r.get("source_id"): r for r in refs if r.get("document_kind")}
    explicit = [a for a in candidates if str(a.id) in ids]
    if len(explicit) == 1:
        candidates = explicit
    if len(candidates) != 1:
        raise ValueError("No unique document")
    item = await proposals.source(db, ctx, candidates[0].id)
    ref = ids.get(str(item.id))
    if ref and ref.get("edit_target_id"):
        raise ValueError("Selected version is not editable")
    if ref and ref.get("id") != str(item.current_version_id):
        if not verify_run or not item.current_version_id:
            raise ValueError("Selected version is not editable")
        current = await proposals.version(db, item, item.current_version_id)
        meta = current.metadata_json or {}
        if (
            meta.get("mode") != "edit"
            or meta.get("parent_version_id") != ref.get("id")
            or meta.get("revision_run_id") != str(verify_run)
        ):
            raise ValueError("Selected version is not editable")
    return item


async def inspect(
    db: AsyncSession,
    ctx: OrgContext,
    cid: uuid.UUID,
    run: uuid.UUID,
    fmt: Format,
    name: str,
    page: int | None,
    metadata_only: bool = False,
):
    refs = await active(db, ctx, cid, run, inspect_only=True)
    notes = _external_notes(cid, refs)
    if notes:
        if len(notes) != 1 or sum(bool(ref.get("annotation_scope")) for ref in refs) != 1:
            raise ValueError("Ambiguous document selection")
        selected = notes[0]
        item = await proposals.source(db, ctx, uuid.UUID(selected["source_id"]))
        if (
            str(item.conversation_id) != selected.get("source_conversation")
            or item.extension != fmt
            or (name and name != selected.get("filename"))
            or selected.get("edit_target_id")
        ):
            raise ValueError("Document selection mismatch")
        base = await proposals.version(db, item, uuid.UUID(selected["id"]))
        if base.sha256 != selected.get(
            "content_sha256"
        ) or not base.original_filename.lower().endswith("." + fmt):
            raise ValueError("Document version mismatch")
        structured_edits.engine(item, version_size=base.size_bytes)
        identity = {
            "filename": selected["filename"],
            "version_id": str(base.id),
            "version": base.version_number,
            "editable": False,
            "pdf": False,
            "source": "selected_version",
        }
        if metadata_only:
            return json.dumps(identity, ensure_ascii=False)
        raw = await file_proposals.read_verified_version(item, base, selected["content_sha256"])
        result = await structured_edits.inspect_bytes(
            item, raw, include_sheet_context=fmt == "xlsx"
        )
    else:
        item = await find_one(db, ctx, cid, refs, fmt, name, verify_run=run)
        if not item.current_version_id:
            raise ValueError
        base = await proposals.version(db, item, item.current_version_id)
        identity = {
            "filename": item.display_name,
            "version_id": str(base.id),
            "version": base.version_number,
            "pdf": "pdf" in conversions.targets(fmt),
        }
        if metadata_only:
            return json.dumps(identity, ensure_ascii=False)
        result = await structured_edits.targets(
            db, ctx, item.id, item.current_version_id, include_sheet_context=fmt == "xlsx"
        )
    fields = [
        f
        for f in result["fields"]
        if f["kind"] not in ("alignment", "picture")
        and (page is None or f.get("page", f.get("slide")) == page)
    ]
    if not fields:
        return "이 쪽에는 안전하게 수정할 수 있는 항목이 없습니다."
    data = {**identity, "fields": fields}
    if result.get("read_only"):
        data["read_only"] = result["read_only"]
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 24000 and "read_only" in data:
        data.pop("read_only")
        data["read_only_omitted"] = True
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 24000:
        return json.dumps(
            {
                **data,
                "fields": [],
                "pages": sorted({f.get("page") or f.get("slide") or 0 for f in fields}),
                "next": "쪽을 하나 지정해 다시 조회하세요.",
            },
            ensure_ascii=False,
        )
    return text


async def revise(
    db: AsyncSession,
    ctx: OrgContext,
    cid: uuid.UUID,
    run: uuid.UUID,
    edit: Revision,
    *,
    reference_only: list[int] | None = None,
):
    refs = await active(db, ctx, cid, run)
    fmt = edit.filename.rsplit(".", 1)[-1].lower()
    if fmt not in ("xlsx", "hwpx", "pptx", "docx"):
        raise ValueError
    item = await find_one(db, ctx, cid, refs, fmt, edit.filename)
    scopes = [r for r in refs if r.get("annotation_scope")]
    if reference_only and not scopes:
        raise HTTPException(422, "OUTSIDE_ANNOTATION")
    if scopes:
        from app.services.artifacts.annotation_scope import check_selection

        pinned = [r for r in scopes if r.get("source_id") == str(item.id)]
        if len(pinned) != 1 or pinned[0].get("id") != str(edit.version_id):
            raise HTTPException(422, "OUTSIDE_ANNOTATION")
        if item.current_version_id != edit.version_id:
            raise HTTPException(409, "VERSION_CONFLICT")
        fields = await structured_edits.targets(db, ctx, item.id, edit.version_id)
        check_selection(
            pinned[0]["annotation_scope"],
            fields["fields"],
            edit.updates,
            edit.sort,
            reference_only=reference_only,
        )
    request_id = uuid.uuid5(edit.version_id, edit.model_dump_json())
    existing = await db.scalar(
        select(ArtifactProposal).where(
            ArtifactProposal.target_id == cid,
            ArtifactProposal.request_id == request_id,
            ArtifactProposal.artifact_id == item.id,
        )
    )
    if existing and existing.result:
        return existing.result
    base = await proposals.version(db, item, edit.version_id)
    if item.current_version_id != edit.version_id:
        raise HTTPException(409, "VERSION_CONFLICT")
    body: document_order.Request | structured_edits.Request
    if edit.sort:
        body = document_order.Request(
            base_version_id=base.id, base_sha256=base.sha256, request_id=request_id, sort=edit.sort
        )
    else:
        body = structured_edits.Request(
            base_version_id=base.id,
            base_sha256=base.sha256,
            request_id=request_id,
            changes=[structured_edits.FieldEdit(**c.model_dump()) for c in edit.updates],
        )
    aid = item.id
    proposal = await structured_edits.stage(db, ctx, aid, body)
    await active(db, ctx, cid, run, lock=True)
    result, _ = await proposals.confirm(
        db,
        ctx,
        aid,
        proposal["proposal_id"],
        proposals.Confirmation(
            base_version_id=edit.version_id, request_id=request_id, digest=proposal["digest"]
        ),
        revision_run_id=run,
    )
    return result


async def export_pdf(
    db: AsyncSession,
    ctx: OrgContext,
    cid: uuid.UUID,
    run: uuid.UUID,
    filename: str,
    version: uuid.UUID,
    *,
    describe: bool = False,
) -> str:
    refs = await active(db, ctx, cid, run)
    fmt = filename.rsplit(".", 1)[-1].lower()
    if fmt not in ("xlsx", "hwpx", "pptx", "docx") or "pdf" not in conversions.targets(fmt):
        raise ValueError
    item = await find_one(db, ctx, cid, refs, fmt, filename)
    if item.current_version_id != version or item.display_name != filename:
        raise ValueError("Document or version changed")
    base = await proposals.version(db, item, version)
    from app.skills.execution.skill_dispatch import active as active_plan

    plan = active_plan()
    from app.chat_recovery.fence import current_run_fence

    fence = current_run_fence()
    if fence and fence.skill_policy_mode == "enforce":
        from app.skills.execution.skill_dispatch import recheck as check_plan

        if (
            not plan
            or not plan.publication
            or plan.publication.db is not db
            or plan.name != "export_saved_pdf"
            or fence.run_id != run
            or fence.conversation_id != cid
            or fence.tenant != ctx
            or plan.args != {"filename": filename, "version_id": str(version)}
        ):
            raise ValueError("approval required")
        await check_plan()
    body = conversions.Conversion(
        target_conversation_id=cid,
        request_id=uuid.uuid5(plan.plan_id if plan else run, f"pdf:{version}"),
        source="artifact",
        source_id=item.id,
        source_version_id=version,
        source_sha256=base.sha256,
        target_format="pdf",
        accept_layout_changes=True,
    )

    async def recheck():
        await active(db, ctx, cid, run, lock=True)
        return run

    if plan:
        publication = plan.publication
        if not fence or not publication or publication.db is not db:
            raise ValueError("missing publication transaction")

        async def authorize_publication():
            await publication.authorize(fence)

        published = await conversions.convert(
            db, ctx, body, verify_run=recheck, authorize_publication=authorize_publication
        )
    else:
        published = await conversions.convert(db, ctx, body, verify_run=recheck)
    name = conversions.result_name(filename, "pdf")
    if not describe:
        return name
    saved = f"파일 목록에 {name} 저장 완료. 원본은 유지됩니다."
    receipt, _ = published
    try:
        async with asyncio.timeout(18):
            output = await proposals.source(db, ctx, uuid.UUID(receipt["artifact_id"]))
            if output.conversation_id != cid or output.extension != "pdf":
                raise ValueError("Unexpected output")
            result = await proposals.version(db, output, uuid.UUID(receipt["version_id"]))
            data = await file_proposals.read_verified_version(output, result, receipt["sha256"])
            pages = json.loads(await document_engine.run("audit", "pdf", "pdf", data))
            if (
                not isinstance(pages, list)
                or not 1 <= len(pages) <= 12
                or not all(
                    isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip()
                    for p in pages
                )
            ):
                raise ValueError("Incomplete audit")
    except (TimeoutError, AppError, HTTPException, ValueError, KeyError):
        return saved + " 저장한 PDF의 쪽 수를 확인하지 못했습니다. 다시 저장할 필요는 없습니다."
    confirmed = saved + f" 저장한 PDF를 다시 열어 총 {len(pages)}쪽을 확인했습니다."
    if fmt != "pptx":
        return confirmed
    try:
        async with asyncio.timeout(5):
            original = await proposals.source(db, ctx, body.source_id)
            if original.conversation_id != cid or original.extension != fmt:
                raise ValueError("Unexpected source")
            raw = await file_proposals.read_verified_version(original, base, body.source_sha256)
            await asyncio.to_thread(printed_documents.verify_slides, raw, pages)
    except (TimeoutError, AppError, HTTPException, ValueError):
        return (
            confirmed
            + " 원본과 글자가 일치하는지는 확인하지 못했습니다. 다시 저장할 필요는 없습니다."
        )
    return (
        confirmed + f" 발표 자료 v{base.version_number}의 각 장을 PDF의 같은 쪽과 대조했습니다."
        " 제목과 본문 글자가 모두 일치합니다(공백 제외). 글자 위치를 검사한 결과"
        " 쪽 경계를 0.5pt 넘게 벗어난 글자는 없었습니다. 디자인 평가는 포함하지 않습니다."
    )
