"""Owner-scoped status, resume and cancellation queries."""

import shutil

from sqlalchemy import select, tuple_

from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.job import Job
from app.models.skill_intake import SkillInstallation, SkillIntake
from app.models.skill_revision import SkillRevision

from . import workflow as flow
from .evidence import now, scope, stage, utc, verify


async def mine(db, ctx, state, cursor, limit):
    await flow.require_private_actor(db, ctx)
    await flow.bind_org(db, ctx.tenant_id, ctx.org_id)
    query = (
        select(SkillIntake).filter_by(**scope(ctx)).where(SkillIntake.source != "attachment_file")
    )
    if cursor:
        previous = await flow.load(db, ctx, cursor)
        query = query.where(
            tuple_(SkillIntake.created_at, SkillIntake.id) < (previous.created_at, previous.id)
        )
    if state:
        query = query.filter_by(state=state)
    rows = (
        await db.scalars(
            query.order_by(SkillIntake.created_at.desc(), SkillIntake.id.desc()).limit(limit)
        )
    ).all()
    return [await flow.view(db, row) for row in rows]


async def retire_review(db, row):
    if row.approval_id:
        approval = await db.get(ApprovalRequest, row.approval_id, with_for_update=True)
        if approval and approval.status == "pending":
            approval.status = "expired"
        row.approval_id = None


async def cancel(db, ctx, intake_id):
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


async def inspection(db, ctx, skill):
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
    revision = await db.scalar(
        select(SkillRevision).filter_by(
            id=skill.current_revision_id, skill_id=skill.id, user_id=ctx.user_id
        )
    )
    return {
        "quality": (revision.metadata_json or {}).get("quality")
        if revision and state == "active"
        else None,
        "revision_id": skill.current_revision_id,
        "hold_state": state,
        "intake_id": link.intake_id if link else None,
    }
