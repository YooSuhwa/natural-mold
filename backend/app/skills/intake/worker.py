import asyncio
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.jobs.context import JobContext
from app.jobs.registry import JobCanceled
from app.models.job import Job
from app.models.skill_intake import SkillInspection
from app.services.execution_contract.identity import digest
from app.skills.package_hash import compute_package_tree_hash

from . import policy, scanner, workflow
from .evidence import decision, now, owner, stage


async def fence(db, ctx, job):
    job.check_canceled()
    row = await workflow.load(db, ctx, UUID(job.payload["id"]), lock=True)
    queued = await db.scalar(
        select(Job)
        .filter_by(id=job.job_id, tenant_id=ctx.tenant_id, org_id=ctx.org_id, actor_id=ctx.user_id)
        .with_for_update()
    )
    if (
        not queued
        or queued.state != "running"
        or queued.cancel_requested
        or queued.attempts != job.attempt
        or not queued.lease_until
        or utc(queued.lease_until) <= now()
        or not job.owns_lease(asyncio.get_running_loop().time())
        or row.job_id != job.job_id
        or row.state != "inspecting"
        or row.generation != job.payload["generation"]
        or utc(row.expires_at) <= now()
    ):
        raise JobCanceled
    return row


async def inspect(job: JobContext) -> dict:
    if not job.actor_id:
        raise JobCanceled
    ctx = OrgContext(job.org_id, job.tenant_id, job.actor_id)
    await job.progress(5)
    async with job.session() as db:
        row = await fence(db, ctx, job)
        root = stage(row)
        expected = row.content_hash
        profile = row.source_ref["profile"]
        fingerprint = scanner.fingerprint()
        await db.commit()
    try:
        if await asyncio.to_thread(compute_package_tree_hash, root) != expected:
            raise ValueError
        task = asyncio.create_task(scanner.scan(root, profile))
        try:
            async with asyncio.timeout(270):
                while not task.done():
                    await asyncio.wait([task], timeout=20)
                    if not task.done():
                        await job.progress(45)
                        job.check_canceled()
                        if not job.owns_lease(asyncio.get_running_loop().time()):
                            raise JobCanceled
                report = task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if (
            await asyncio.to_thread(compute_package_tree_hash, root) != expected
            or fingerprint != scanner.fingerprint()
        ):
            raise ValueError
    except (ValueError, OSError, TimeoutError):
        async with job.session() as db:
            row = await fence(db, ctx, job)
            row.state = "retry_required"
            await db.commit()
        return {"status": "retry_required"}
    await job.progress(90)
    async with job.session() as db:
        row = await fence(db, ctx, job)
        item = SkillInspection(
            **owner(row),
            intake_id=row.id,
            attempt=job.attempt,
            generation=row.generation,
            content_hash=row.content_hash,
            profile_digest=row.profile_digest,
            fingerprint=fingerprint,
            report=report,
            report_digest=digest(report),
            expires_at=now() + timedelta(days=38),
        )
        db.add(item)
        await db.flush()
        row.inspection_id = item.id
        rules = await policy.current(db, row.tenant_id)
        outcome = decision(row, item, rules)
        state = {"block": "blocked", "retry": "retry_required"}.get(outcome["decision"], "ready")
        row.state = state
        if rules.mode == "enforce" and not rules.stopped:
            await workflow.inspected_existing(db, ctx, row, outcome, item)
            state = row.state
        await workflow.audit(db, row, "blocked" if state == "blocked" else "inspected")
        await db.commit()
    if state in {"committed", "expired", "blocked"}:
        import shutil

        await asyncio.to_thread(shutil.rmtree, root.parent, ignore_errors=True)
    return {"status": state}
