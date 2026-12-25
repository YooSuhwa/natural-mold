"""Owner-scoped status, resume and cancellation queries."""

import shutil

from sqlalchemy import select, tuple_

from app.authz.skill_intake_scope import installed_parent
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.job import Job
from app.models.skill_intake import SkillInstallation, SkillIntake
from app.models.skill_revision import SkillRevision

from . import workflow as flow
from .evidence import now, scope, stage, utc, verify
from .owner_check import WAITING, describe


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
    if state == "expired":
        query = query.where(
            (SkillIntake.state == "expired")
            | (SkillIntake.state.not_in(flow.CLOSED) & (SkillIntake.expires_at <= now()))
        )
    elif state == "retry_required":
        query = query.where(
            SkillIntake.state.in_(
                ("retry_required", "inspecting", "ready", "awaiting_review", "approved")
            )
        )
    elif state:
        query = query.filter_by(state=state)
    query = query.order_by(SkillIntake.created_at.desc(), SkillIntake.id.desc())
    result = []
    batch_query = query
    while len(result) < limit:
        batch = limit if not state else max(limit, 25)
        rows = (await db.scalars(batch_query.limit(batch))).all()
        for row in rows:
            card = await flow.view(db, row)
            if not state or card["state"] == state:
                result.append(card)
                if len(result) == limit:
                    return result
        if len(rows) < batch:
            break
        batch_query = query.where(
            tuple_(SkillIntake.created_at, SkillIntake.id) < (rows[-1].created_at, rows[-1].id)
        )
    return result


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
        state = "grace" if link and link.hold_state == "grace" else "active"
    except AppError:
        state = "held" if link else "pending"
        if link and link.hold_state == "pending":
            pending = await flow.load(db, ctx, link.intake_id)
            if pending.state == "inspecting":
                state = "pending"
    revision = await db.scalar(
        select(SkillRevision).filter_by(id=skill.current_revision_id, skill_id=skill.id)
    )
    from sqlalchemy import func

    from app.models.skill_usage_event import SkillUsageEvent

    past = await db.scalars(
        select(SkillRevision)
        .where(SkillRevision.skill_id == skill.id)
        .order_by(SkillRevision.revision_number.desc())
        .limit(100)
    )
    history = [
        {
            "revision_id": v.id,
            "number": v.revision_number,
            "state": "current"
            if v.id == skill.current_revision_id
            else (v.metadata_json or {}).get("intake_archive", {}).get("state", "pending"),
        }
        for v in past
    ]
    waiting = None
    if link and state == "held":
        intake = await flow.load(db, ctx, link.intake_id)
        if changes := intake.source_ref.get(WAITING):
            waiting = await describe(db, skill.id, changes)
    unresolved = await db.scalar(
        select(func.count())
        .select_from(SkillUsageEvent)
        .filter_by(
            skill_id=skill.id,
            user_id=ctx.user_id,
            source_kind="chat_execution",
            skill_revision_id=None,
        )
    )
    examples = []
    if state in ("active", "grace"):
        from app.agent_runtime.skill_builder.trigger_eval import (
            classify_trigger,
            generate_trigger_examples,
        )

        params = {"name": skill.name, "description": skill.description or ""}
        examples = [
            {
                "input": item.query,
                "expected_skill": skill.slug if item.should_trigger else None,
                "selected": classify_trigger(**params, query=item.query),
            }
            for item in generate_trigger_examples(
                **params, intent=f"{skill.name} 기능을 사용해 주세요"
            )
            if item.query.strip()
        ]
    return {
        "keyword_preview": examples,
        "owner_check": waiting,
        "history": history,
        "unresolved_usage": unresolved,
        "quality": (revision.metadata_json or {}).get("quality")
        if revision and state in ("active", "grace")
        else None,
        "revision_id": skill.current_revision_id,
        "hold_state": state,
        "grace_until": link.grace_until if link and state == "grace" else None,
        "intake_id": link.intake_id if link else None,
    }


async def operations(db, ctx):
    """Current organization only, no package contents or private locations."""
    from sqlalchemy import and_, func, literal, or_

    from app.models.skill import Skill
    from app.models.skill_intake import SkillInspection

    from . import scanner

    await flow.require_private_actor(db, ctx)
    await flow.bind_org(db, ctx.tenant_id, ctx.org_id)
    boundary = {"tenant_id": ctx.tenant_id, "org_id": ctx.org_id}
    rules = await flow.policy.current(db, ctx.tenant_id)
    installs = (
        select(Skill.id, SkillInstallation.hold_state)
        .outerjoin(
            SkillInstallation,
            installed_parent(),
        )
        .outerjoin(SkillInspection, SkillInspection.id == SkillInstallation.inspection_id)
        .outerjoin(SkillIntake, SkillIntake.id == SkillInstallation.intake_id)
        .where(Skill.tenant_id == ctx.tenant_id, Skill.org_id == ctx.org_id)
    )
    total = await db.scalar(select(func.count()).select_from(installs.subquery()))
    held = installs.where(
        or_(
            SkillInstallation.id.is_(None),
            SkillInstallation.hold_state != "active",
            SkillInspection.id.is_(None),
            SkillIntake.result["policy_version"].as_integer().is_(None),
            SkillIntake.result["policy_version"].as_integer() != rules.version,
            literal(rules.execution_stopped),
            SkillInspection.expires_at <= now(),
            SkillInspection.fingerprint != scanner.fingerprint(),
        )
    )
    count = await db.scalar(select(func.count()).select_from(held.subquery()))
    issues = (
        select(SkillIntake.id, SkillIntake.source, SkillIntake.created_at)
        .filter_by(**boundary)
        .where(
            SkillIntake.expires_at > now(),
            or_(
                SkillIntake.state == "retry_required",
                and_(
                    SkillIntake.state == "inspecting",
                    SkillIntake.job_id.in_(
                        select(Job.id).where(
                            Job.tenant_id == ctx.tenant_id,
                            Job.org_id == ctx.org_id,
                            Job.state.in_(["failed", "canceled"]),
                        )
                    ),
                ),
            ),
        )
    )
    failures = await db.scalar(select(func.count()).select_from(issues.subquery()))
    return {
        "total": total,
        "holds": count,
        "failures": failures,
        "held": [
            {"id": k, "state": "stale" if state == "active" else state or "pending"}
            for k, state in (await db.execute(held.order_by(Skill.id).limit(100)))
        ],
        "failed": [
            {"id": k, "source": kind, "created_at": created}
            for k, kind, created in (
                await db.execute(issues.order_by(SkillIntake.created_at).limit(100))
            )
        ],
    }


async def admin_retry(db, ctx, key, uid):
    from app.authz.org_context import OrgContext

    await flow.require_private_actor(db, ctx)
    await flow.bind_org(db, ctx.tenant_id, ctx.org_id)
    row = await db.scalar(
        select(SkillIntake)
        .filter_by(tenant_id=ctx.tenant_id, org_id=ctx.org_id, id=uid)
        .with_for_update()
    )
    if not row:
        raise AppError("not_found", "검사 요청을 찾을 수 없습니다.", 404)
    owner = OrgContext(ctx.org_id, ctx.tenant_id, row.user_id)
    await flow.require_private_actor(db, owner)
    await retry(db, owner, row, key, actor=ctx.user_id)
    return {"id": uid, "state": row.state}


async def retry(db, ctx, row, key, *, actor=None):
    rules = await flow.policy.current(db, ctx.tenant_id)
    if not rules.accepts(row.source):
        raise flow.conflict()
    view = await flow.view(db, row)
    if view["state"] in flow.CLOSED or not key.strip():
        raise flow.conflict()
    signature = flow.digest(["retry", str(row.id), key])
    attempts = row.source_ref.get("retry_keys", [])
    if signature in attempts:
        return view
    if view["state"] != "retry_required":
        raise flow.conflict()
    await retire_review(db, row)
    row.source_ref = {**row.source_ref, "retry_keys": [*attempts, signature]}
    await flow.enqueue(db, ctx, row)
    await flow.audit(db, row, "retry_requested", actor or ctx.user_id)
    await db.commit()
    return await flow.view(db, row)
