"""Resolve explicit sources only within the current private conversation.

The persisted version, not the agent's working directory, includes user edits.
Read before rendering and check again under the publication transaction.
"""

import asyncio
import hashlib
import re
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.artifact_scope import private_artifact_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.schemas.document_editing import MAX_EDIT_BYTES, EditorInput, Sha256
from app.services.artifacts import file_proposals, office_checks, proposals
from app.services.document_studio import photos, report, workbook
from app.services.document_studio.models import Analysis, Deck, Draft, Report


class Revision(EditorInput):
    artifact: UUID
    version: UUID
    sha256: Sha256


class Receipt(EditorInput):
    studio_receipt: Literal[1]
    draft: Draft
    sources: dict[str, Revision]
    sheet: Analysis | None
    brief: Report | None
    pictures: dict[str, Sha256]


class AuthorReceipt(EditorInput):
    studio_receipt: Literal[2]
    name: str
    kind: Literal["hwpx", "xlsx", "pptx"]
    sources: dict[str, Revision]
    program: Sha256
    image: str
    digest: Sha256


class SourceError(ValueError):
    pass


def filenames(spec: Analysis | Report | Deck) -> set[str]:
    if isinstance(spec, Analysis):
        return set()
    names = {spec.workbook}
    if spec.image:
        names.add(spec.image)
    if isinstance(spec, Deck):
        names.add(spec.report)
        if spec.detail_image:
            names.add(spec.detail_image)
    return names


async def load(db: AsyncSession, ctx: OrgContext, cid: UUID, draft: Draft, *, lock: bool):
    refs, raw = await read_inputs(db, ctx, cid, filenames(draft.document), lock=lock, legacy=True)
    return await asyncio.to_thread(snapshot, draft, refs, raw)


async def _masked_studio_image(
    db: AsyncSession, ctx: OrgContext, cid: UUID, name: str, *, lock: bool
) -> ConversationArtifact | None:
    """Older image-generation releases used nanosecond filenames. Keep the alias in the sandbox."""
    mask = re.fullmatch(r"image-([0-9]*)\[RRN_MASKED\]([0-9]*)\.(png|jpe?g)", name)
    if not mask or len(mask[1] + mask[2]) != 6:
        return None
    pattern = "image-" + mask[1] + "_" * 13 + mask[2] + "." + mask[3]
    candidates = (
        await db.execute(
            select(ConversationArtifact.id, ConversationArtifact.current_version_id)
            .join(ArtifactVersion, ArtifactVersion.id == ConversationArtifact.current_version_id)
            .where(
                private_artifact_predicate(ctx),
                ConversationArtifact.conversation_id == cid,
                ConversationArtifact.status == "ready",
                ConversationArtifact.artifact_kind == "image",
                ConversationArtifact.source_tool_name == "execute_in_skill",
                ConversationArtifact.logical_path.like(pattern),
                ArtifactVersion.artifact_id == ConversationArtifact.id,
                ArtifactVersion.version_number == 1,
            )
            .limit(2)
        )
    ).all()
    if len(candidates) != 1:
        return None
    artifact_id, version_id = candidates[0]
    row = await proposals.source(db, ctx, artifact_id, lock=lock)
    if (
        row.source_tool_name != "execute_in_skill"
        or row.artifact_kind != "image"
        or row.current_version_id != version_id
    ):
        return None
    timestamp = re.fullmatch(r"image-([0-9]{19})\.(png|jpe?g)", row.logical_path)
    if (
        not timestamp
        or not row.logical_path.startswith("image-" + mask[1])
        or not row.logical_path.endswith(mask[2] + "." + mask[3])
    ):
        return None
    generated = datetime.fromtimestamp(int(timestamp[1]) / 1_000_000_000, UTC).replace(tzinfo=None)
    if abs((row.created_at - generated).total_seconds()) > 120:
        return None
    return row


async def read_inputs(
    db: AsyncSession,
    ctx: OrgContext,
    cid: UUID,
    names: set[str],
    *,
    lock: bool,
    legacy: bool = False,
):
    await require_private_actor(db, ctx)
    await proposals.destination(db, ctx, cid, lock=lock)
    remaining = MAX_EDIT_BYTES
    raw: dict[str, bytes] = {}
    refs: dict[str, Revision] = {}
    for name in sorted(names):
        ids = (
            await db.scalars(
                select(ConversationArtifact.id)
                .where(
                    private_artifact_predicate(ctx),
                    ConversationArtifact.conversation_id == cid,
                    ConversationArtifact.logical_path == name,
                    ConversationArtifact.status == "ready",
                )
                .limit(2)
            )
        ).all()
        row = None
        if len(ids) == 1:
            item = await proposals.source(db, ctx, ids[0], lock=lock)
            if item.logical_path == name:
                row = item
        elif not ids and not legacy:
            row = await _masked_studio_image(db, ctx, cid, name, lock=lock)
        if row is None:
            raise SourceError(
                "현재 채팅에 저장한 원본의 파일 이름과 확장자를 확인해 주세요."
                " 같은 이름의 파일이 여러 개면 사용할 수 없습니다."
            )
        if (
            not row.current_version_id
            or not row.sha256
            or row.conversation_id != cid
            or any(ref.artifact == row.id for ref in refs.values())
            or not 0 < row.size_bytes <= remaining
        ):
            raise SourceError("원본 파일을 다시 열어 확인해 주세요.")
        if not legacy:
            remaining -= row.size_bytes
        refs[name] = Revision(artifact=row.id, version=row.current_version_id, sha256=row.sha256)
        raw[name] = await file_proposals.read_base(db, row, row.current_version_id, row.sha256)
    return refs, raw


def snapshot(draft: Draft, refs: dict[str, Revision], raw: dict[str, bytes]):
    doc = draft.document
    sheet = None
    brief = None
    pictures: dict[str, bytes] = {}
    if isinstance(doc, (Report, Deck)):
        try:
            _, sheet = workbook.parse(office_checks.check_office(raw[doc.workbook], "xlsx"))
        except (ValueError, KeyError) as exc:
            raise SourceError("엑셀 스튜디오로 만든 분석표의 최신 파일을 지정해 주세요.") from exc
        if isinstance(doc, Deck):
            try:
                brief = report.read(raw[doc.report], sheet, doc.workbook)
            except (ValueError, KeyError, IndexError) as exc:
                raise SourceError(
                    "보고서와 분석표의 표와 차트가 일치하는지 확인해 주세요."
                ) from exc
            if doc.image:
                pictures["cover"] = photos.prepare(raw[doc.image], "cover")
            if doc.detail_image:
                pictures["detail"] = photos.prepare(raw[doc.detail_image], "detail")
        elif doc.image:
            pictures["report"] = photos.prepare(raw[doc.image], "report")
    return Receipt(
        studio_receipt=1,
        draft=draft,
        sources=refs,
        sheet=sheet,
        brief=brief,
        pictures={k: hashlib.sha256(v).hexdigest() for k, v in pictures.items()},
    ), pictures


async def recheck(db: AsyncSession, ctx: OrgContext, cid: UUID, receipt: Receipt | AuthorReceipt):
    if isinstance(receipt, AuthorReceipt):
        from app.services.artifacts import document_engine

        refs, _ = await read_inputs(db, ctx, cid, set(receipt.sources), lock=True)
        if (
            refs != receipt.sources
            or not document_engine.enabled("studio")
            or receipt.image != document_engine.image("studio")
        ):
            raise SourceError("제작 환경이나 원본이 바뀌었습니다. 다시 검사하세요.")
        return
    actual, _ = await load(db, ctx, cid, receipt.draft, lock=True)
    if actual != receipt:
        raise SourceError(
            "만드는 동안 원본이 바뀌었습니다. 최신 버전을 확인한 뒤 다시 요청해 주세요."
        )
