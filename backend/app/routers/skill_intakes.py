import shutil
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, UploadFile
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import SELF, authz_policy
from app.authz.resource_lifecycle import apply_lifecycle
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.skill_access import authorize_skill, require_create_skill
from app.config import settings
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.job import Job
from app.models.skill_intake import SkillInstallation, SkillIntake
from app.schemas.skill import SkillCreate
from app.skills.intake import attachments, github, policy, review, sources
from app.skills.intake import workflow as flow
from app.skills.intake.evidence import now, scope, stage, utc, verify

router = APIRouter(tags=["skill-intakes"])
path = "/api/skill-intakes"
DB = Annotated[AsyncSession, Depends(get_db)]
Context = Annotated[OrgContext, Depends(get_org_context)]
Authz = Annotated[AuthzService, Depends(get_authz)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]
csrf = [Depends(verify_csrf)]


User = Annotated[CurrentUser, Depends(get_current_user)]


class Proof(BaseModel):
    decision_digest: str = Field(pattern="^[0-9a-f]{64}$")
    report_digest: str = Field(pattern="^[0-9a-f]{64}$")
    confirmed: StrictBool = False


@router.post(path, status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def upload(file: UploadFile, db: DB, ctx: Context, authz: Authz, key: Key):
    await require_create_skill(authz, ctx)
    if not (file.filename or "").lower().endswith((".skill", ".zip")):
        raise AppError("invalid_file", "스킬 패키지를 선택해 주세요.", 422)
    data = await file.read(settings.skill_max_package_bytes + 1)
    if len(data) > settings.skill_max_package_bytes:
        raise AppError("package_too_large", "파일 용량을 줄여 주세요.", 413)
    return await flow.view(db, await flow.submit(db, ctx, key, "upload", data))


@router.post(path + "/text", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def text(body: SkillCreate, db: DB, ctx: Context, authz: Authz, key: Key):
    await require_create_skill(authz, ctx)
    return await flow.view(db, await flow.submit(db, ctx, key, "text", body))


@router.get(path)
@authz_policy(SELF)
async def mine(
    db: DB,
    ctx: Context,
    state: str | None = None,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
):
    await flow.require_private_actor(db, ctx)
    await flow.bind_org(db, ctx.tenant_id, ctx.org_id)
    query = (
        select(SkillIntake).filter_by(**scope(ctx)).where(SkillIntake.source != "attachment_file")
    )
    if cursor:
        previous = await flow.load(db, ctx, cursor)
        query = query.where(SkillIntake.created_at < previous.created_at)
    if state:
        query = query.filter_by(state=state)
    rows = (await db.scalars(query.order_by(SkillIntake.created_at.desc()).limit(limit))).all()
    return [await flow.view(db, row) for row in rows]


@router.get(path + "/capabilities")
@authz_policy(SELF)
async def capabilities(db: DB, ctx: Context):
    rules = await policy.current(db, ctx.tenant_id)
    return {
        "mode": rules.mode,
        "sources": rules.sources,
        "stopped": rules.stopped,
        "evaluation_enabled": rules.evaluation_enabled and not rules.execution_stopped,
    }


@router.get(path + "/{intake_id}")
@authz_policy(SELF)
async def detail(intake_id: UUID, db: DB, ctx: Context):
    return await flow.view(db, await flow.load(db, ctx, intake_id))


@router.post(path + "/{intake_id}/commit", status_code=201, dependencies=csrf)
@authz_policy(SELF)
async def commit(
    user: User, intake_id: UUID, proof: Proof, db: DB, ctx: Context, authz: Authz, key: Key
):
    row = await flow.load(db, ctx, intake_id, lock=True)
    if row.target_id:
        await authorize_skill(db, authz, ctx, row.target_id, "can_edit")
    else:
        await require_create_skill(authz, ctx)
    result, change = await flow.confirm(db, ctx, row, proof, authz, user)
    if change:
        await apply_lifecycle(change, authz)
    return result


@router.post(path + "/{intake_id}/review-request", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def request_review(intake_id: UUID, proof: Proof, db: DB, ctx: Context, key: Key):
    row = await flow.load(db, ctx, intake_id, lock=True)
    await review.request_review(db, row, proof)
    return await flow.view(db, row)


@router.post(path + "/{intake_id}/retry", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def retry(intake_id: UUID, db: DB, ctx: Context, key: Key):
    row = await flow.load(db, ctx, intake_id, lock=True)
    rules = await policy.current(db, ctx.tenant_id)
    if (
        rules.stopped
        or rules.mode == "off"
        or row.source not in rules.sources
        or (await flow.view(db, row))["state"] != "retry_required"
    ):
        raise flow.conflict()
    await flow.enqueue(db, ctx, row)
    await db.commit()
    return await flow.view(db, row)


@router.delete(path + "/{intake_id}", status_code=204, dependencies=csrf)
@authz_policy(SELF)
async def cancel(intake_id: UUID, db: DB, ctx: Context) -> Response:
    row = await flow.load(db, ctx, intake_id, lock=True)
    if row.state in flow.CLOSED or utc(row.expires_at) <= now():
        raise flow.conflict()
    row.state = "canceled"
    if row.job_id:
        job = await db.get(Job, row.job_id, with_for_update=True)
        if job and not flow.jobs.is_finished(job.state):
            await flow.jobs.request_cancel(db, job)
    if row.approval_id:
        approval = await db.get(ApprovalRequest, row.approval_id, with_for_update=True)
        if approval and approval.status == "pending":
            approval.status = "canceled"
    await db.commit()
    shutil.rmtree(stage(row).parent, ignore_errors=True)
    return Response(status_code=204)


installed = "/api/skills/{skill_id}/inspection"


@router.get(installed)
@authz_policy(SELF)
async def inspection(skill_id: UUID, db: DB, ctx: Context, authz: Authz):
    skill = await authorize_skill(db, authz, ctx, skill_id, "can_edit")
    link = await db.scalar(
        select(SkillInstallation).filter_by(
            **scope(ctx), skill_id=skill.id, revision_id=skill.current_revision_id
        )
    )
    try:
        await verify(db, ctx, skill, required=True)
        state = "active"
    except AppError:
        state = "held" if link else "pending"
        if link and link.hold_state == "pending":
            pending = await flow.load(db, ctx, link.intake_id)
            if pending.state == "inspecting":
                state = "pending"
    return {
        "revision_id": skill.current_revision_id,
        "hold_state": state,
        "intake_id": link.intake_id if link else None,
    }


@router.post(installed + "/rescan", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def rescan(skill_id: UUID, db: DB, ctx: Context, authz: Authz, key: Key):
    skill = await authorize_skill(db, authz, ctx, skill_id, "can_edit")
    return await flow.view(db, await flow.submit(db, ctx, key, "existing", skill))


@router.post(path + "/marketplace", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def marketplace(
    data: sources.Market, user: User, db: DB, ctx: Context, authz: Authz, key: Key
):
    await require_create_skill(authz, ctx)
    raw, candidate, ref = await sources.market(db, ctx, user, authz, data)
    return await flow.view(
        db, await flow.submit(db, ctx, key, "marketplace", raw, ref=ref, external=candidate)
    )


@router.post(path + "/builder", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def builder(data: sources.Builder, db: DB, ctx: Context, authz: Authz, key: Key):
    await require_create_skill(authz, ctx)
    raw, candidate, ref = await sources.draft(db, ctx, authz, data)
    return await flow.view(
        db, await flow.submit(db, ctx, key, "builder", raw, ref=ref, external=candidate)
    )


@router.post(path + "/github", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def from_github(data: github.GitHub, db: DB, ctx: Context, authz: Authz, key: Key):
    await require_create_skill(authz, ctx)
    return await flow.view(db, await github.receive(db, ctx, key, data))


@router.post(path + "/{intake_id}/select", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def choose(
    intake_id: UUID, data: github.SkillFolderSelection, db: DB, ctx: Context, authz: Authz, key: Key
):
    await require_create_skill(authz, ctx)
    row = await flow.load(db, ctx, intake_id, lock=True)
    return await flow.view(db, await github.choose(db, ctx, row, data, key))


@router.post(path + "/attachment-files", status_code=201, dependencies=csrf)
@authz_policy(SELF)
async def upload_attachment(
    file: UploadFile,
    db: DB,
    ctx: Context,
    authz: Authz,
    key: Key,
    conversation_id: UUID | None = None,
):
    await require_create_skill(authz, ctx)
    row = await attachments.upload(db, ctx, key, file, conversation_id)
    return {"upload_id": row.id, "expires_at": row.expires_at}


@router.post(path + "/attachment", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def from_attachment(
    data: attachments.Attachment, db: DB, ctx: Context, authz: Authz, key: Key
):
    await require_create_skill(authz, ctx)
    return await flow.view(db, await attachments.receive(db, ctx, key, data))


class DraftProof(Proof):
    session_id: UUID
    version: str
    consent: StrictBool


@router.post(path + "/{intake_id}/unpack-to-draft", status_code=201, dependencies=csrf)
@authz_policy(SELF)
async def unpack(
    intake_id: UUID, proof: DraftProof, db: DB, ctx: Context, authz: Authz, key: Key, user: User
):
    await require_create_skill(authz, ctx)
    row = await flow.load(db, ctx, intake_id, lock=True)
    if not proof.consent:
        raise flow.conflict()
    result, _ = await flow.confirm(db, ctx, row, proof, authz, user, unpack=True)
    return result


async def current_intake(skill_id, db, ctx, authz):
    current = await inspection(skill_id, db, ctx, authz)
    if not current["intake_id"]:
        raise flow.conflict()
    return await flow.load(db, ctx, current["intake_id"], lock=True)


@router.post(installed + "/review-request", status_code=202, dependencies=csrf)
@authz_policy(SELF)
async def installed_review(
    skill_id: UUID, proof: Proof, db: DB, ctx: Context, authz: Authz, key: Key
):
    row = await current_intake(skill_id, db, ctx, authz)
    await review.request_review(db, row, proof)
    return await flow.view(db, row)


@router.post(installed + "/confirm", dependencies=csrf)
@authz_policy(SELF)
async def installed_confirm(
    skill_id: UUID, proof: Proof, db: DB, ctx: Context, authz: Authz, key: Key, user: User
):
    row = await current_intake(skill_id, db, ctx, authz)
    result, _ = await flow.confirm(db, ctx, row, proof, authz, user)
    return result
