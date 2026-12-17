"""Skill uploads are never message attachments and cannot enter document extraction."""

import asyncio
import hashlib
import shutil
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.authz.conversation_scope import load_private_conversation
from app.authz.execution_mode import bind_org
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.exceptions import AppError
from app.models.skill_intake import SkillIntake
from app.services import skill_builder_service
from app.services import skill_draft_workspace as workspace
from app.services.execution_contract.identity import digest

from . import policy, workflow
from .evidence import now, scope, stage, utc


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: UUID
    conversation_id: UUID | None = None
    purpose: Literal["draft", "install"] = "install"


async def access(db, ctx, conversation_id):
    await require_private_actor(db, ctx)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    if conversation_id:
        conv = await load_private_conversation(db, conversation_id, ctx)
        if not conv or conv.user_id != ctx.user_id or conv.source in {"room", "independent_job"}:
            raise AppError("not_found", "첨부 파일을 찾을 수 없습니다.", 404)
    rules = await policy.current(db, ctx.tenant_id)
    if rules.stopped or rules.mode == "off" or "attachment" not in rules.sources:
        raise AppError("source_disabled", "스킬 첨부가 꺼져 있습니다.", 403)


async def upload(db, ctx, key, file, conversation_id):
    await access(db, ctx, conversation_id)
    if not (file.filename or "").lower().endswith((".zip", ".skill")):
        raise AppError("invalid_file", "스킬 패키지를 선택해 주세요.", 422)
    data = await file.read(settings.skill_max_package_bytes + 1)
    if len(data) > settings.skill_max_package_bytes:
        raise AppError("package_too_large", "파일 용량을 줄여 주세요.", 413)
    ref = {
        "conversation_id": str(conversation_id) if conversation_id else None,
        "size": len(data),
        "sha": hashlib.sha256(data).hexdigest(),
    }
    identity = digest(["upload", key])
    row = await db.scalar(select(SkillIntake).filter_by(**scope(ctx), key=identity))
    if row:
        if (
            row.body_digest != digest(ref)
            or row.state != "uploaded"
            or utc(row.expires_at) <= now()
        ):
            raise workflow.conflict()
        return row
    row = SkillIntake(
        id=uuid4(),
        **scope(ctx),
        key=identity,
        body_digest=digest(ref),
        source="attachment_file",
        source_ref=ref,
        content_hash=ref["sha"],
        profile_digest=digest(ref),
        state="uploaded",
        expires_at=now() + timedelta(hours=1),
    )
    db.add(row)
    await db.flush()
    root = stage(row).parent
    try:
        await asyncio.to_thread(root.mkdir, parents=True, mode=0o700)
        await asyncio.to_thread((root / "upload").write_bytes, data)
        await db.commit()
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise
    return row


async def read(db, ctx, data, *, staged_hash=None):
    await access(db, ctx, data.conversation_id)
    row = await workflow.load(db, ctx, data.upload_id, lock=True)
    if (
        row.source != "attachment_file"
        or row.source_ref["conversation_id"] != data.model_dump(mode="json")["conversation_id"]
    ):
        raise workflow.conflict()
    expired = utc(row.expires_at) <= now()
    if staged_hash is not None and staged_hash != row.content_hash:
        raise workflow.conflict()
    if expired and staged_hash and row.state == "expired" and row.source_ref.get("auto_purged"):
        # Only a previously staged intake can use the receipt left by scheduled GC.
        return None
    if row.state != "uploaded" or (expired and staged_hash is None):
        raise workflow.conflict()
    path = stage(row).parent / "upload"
    try:
        raw = await asyncio.to_thread(path.read_bytes)
    except OSError:
        raise workflow.conflict() from None
    if len(raw) != row.source_ref["size"] or hashlib.sha256(raw).hexdigest() != row.content_hash:
        raise workflow.conflict()
    return raw


async def receive(db, ctx, key, data):
    await workflow.serialize_source(db, ctx, "attachment")
    raw = await read(db, ctx, data)
    if raw is None:
        raise workflow.conflict()
    ref = {"attachment": data.model_dump(mode="json"), "purpose": data.purpose}
    hashed = hashlib.sha256(raw).hexdigest()
    for old in await db.scalars(
        select(SkillIntake)
        .filter_by(**scope(ctx), source="attachment")
        .where(SkillIntake.created_at >= now() - timedelta(hours=1))
    ):
        if (
            old.state not in workflow.CLOSED
            and old.source_ref.get("purpose") == data.purpose
            and old.source_ref.get("attachment", {}).get("conversation_id")
            == ref["attachment"]["conversation_id"]
            and old.source_ref["archive_sha256"] == hashed
            and utc(old.expires_at) > now()
        ):
            try:
                original = await read(
                    db, ctx, Attachment.model_validate(old.source_ref["attachment"])
                )
            except AppError:
                continue
            if original == raw:
                return old
    return await workflow.submit(db, ctx, key, "attachment", raw, ref=ref)


async def unpack(db, ctx, row, entries, proof):
    parent = await skill_builder_service.get_session(db, proof.session_id, ctx)
    if not parent or parent.updated_at.isoformat() != proof.version:
        raise workflow.conflict()
    session = await skill_builder_service.create_session(
        db, context=ctx, user_request="첨부한 스킬을 검토해 주세요."
    )
    path = workspace.create_workspace(session.id)
    root = workspace.resolve_workspace_dir(path)
    try:
        for name, body in entries:
            target = root / name
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(target.write_bytes, body)
        draft = await asyncio.to_thread(workspace.build_draft_package, path)
        session.draft_package = draft.model_dump(mode="json")
        session.draft_workspace_path = path
        session.status = "review"
        row.state = "committed"
        row.result = {
            "draft_id": str(session.id),
            "report_digest": proof.report_digest,
            "decision_digest": proof.decision_digest,
        }
        await workflow.audit(db, row, "committed", ctx.user_id)
        await db.commit()
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise
    shutil.rmtree(stage(row).parent, ignore_errors=True)
    return row.result, None
