import asyncio
import fcntl
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.jobs.context import JobContext
from app.jobs.registry import JobCanceled
from app.models.job import Job
from app.models.skill_intake import SkillInspection, SkillIntake
from app.services.execution_contract.identity import digest
from app.skills.package_hash import PackageHashError, compute_package_tree_hash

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
        or not (await policy.current(db, ctx.tenant_id)).accepts(row.source)
    ):
        raise JobCanceled
    return row


@asynccontextmanager
async def scan_slot(job, path):
    with path.open("ab") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
                await job.progress(10)
                job.check_canceled()
                if not job.owns_lease(asyncio.get_running_loop().time()):
                    raise JobCanceled from None
        yield


async def overlapping_result(db, row, fingerprint):
    if row.target_id or row.generation != 1:
        return None
    previous = await db.scalar(
        select(SkillInspection)
        .filter_by(
            **owner(row),
            fingerprint=fingerprint,
            content_hash=row.content_hash,
            profile_digest=row.profile_digest,
        )
        .where(
            SkillInspection.intake_id != row.id,
            SkillInspection.created_at
            >= select(SkillIntake.created_at).filter_by(**owner(row), id=row.id).scalar_subquery(),
            SkillInspection.expires_at > now(),
        )
        .order_by(SkillInspection.created_at.desc())
        .limit(1)
    )
    if (
        previous
        and previous.report_digest == digest(previous.report)
        and previous.report.get("complete")
        and previous.report.get("execution_successful")
    ):
        return previous.report, previous.expires_at
    return None


async def inspect(job: JobContext) -> dict:
    if not job.actor_id:
        raise JobCanceled
    ctx = OrgContext(job.org_id, job.tenant_id, job.actor_id)
    await job.progress(5)
    async with job.session() as db:
        row = await fence(db, ctx, job)
        root = stage(row)
        expected = row.content_hash
        fingerprint = scanner.fingerprint()
        slot = digest(
            [str(ctx.org_id), str(ctx.user_id), expected, row.profile_digest, fingerprint]
        )[:3]
        await db.commit()
    async with scan_slot(job, root.parent.parent / f".lock-{slot}"):
        async with job.session() as db:
            row = await fence(db, ctx, job)
            profile = row.source_ref["profile"]
            cached = await overlapping_result(db, row, fingerprint)
            await db.commit()
        return await complete(job, ctx, root, expected, profile, fingerprint, cached)


async def complete(job, ctx, root, expected, profile, fingerprint, cached):
    try:
        if await asyncio.to_thread(compute_package_tree_hash, root) != expected:
            raise ValueError
        if cached:
            report = cached[0]
        else:
            task = asyncio.create_task(scanner.scan(root, profile))
            try:
                async with asyncio.timeout(270):
                    while not task.done():
                        await asyncio.wait([task], timeout=20)
                        if not task.done():
                            await job.progress(45)
                            async with job.session() as db:
                                await fence(db, ctx, job)
                                await db.commit()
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
    except (ValueError, OSError, TimeoutError, PackageHashError):
        async with job.session() as db:
            row = await fence(db, ctx, job)
            row.state = "retry_required"
            from .notices import status

            await status(db, row, row.state)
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
            expires_at=cached[1] if cached else now() + timedelta(days=38),
        )
        db.add(item)
        await db.flush()
        row.inspection_id = item.id
        rules = await policy.current(db, row.tenant_id)
        outcome = decision(row, item, rules)
        state = {"block": "blocked", "retry": "retry_required"}.get(outcome["decision"], "ready")
        row.state = state
        if rules.mode != "enforce":
            row.result = row.result or {"outcome": "observed"}
        elif outcome["decision"] != "retry" or not row.result:
            row.result = {"outcome": outcome["decision"]}
        if state == "ready" and row.source_ref.get("owner_check"):
            row.expires_at = now() + timedelta(days=30)
        if rules.mode == "enforce" and not rules.stopped:
            await workflow.inspected_existing(db, ctx, row, outcome, item)
            state = row.state
        from .notices import status

        if state in ("blocked", "retry_required"):
            await status(db, row, state)
        elif row.target_id and state == "ready":
            link = await db.scalar(
                select(workflow.SkillInstallation).filter_by(**owner(row), intake_id=row.id)
            )
            if link:
                await status(db, row, "grace" if link.hold_state == "grace" else "held")
        await workflow.audit(db, row, "blocked" if state == "blocked" else "inspected")
        await db.commit()
    if state in {"committed", "expired", "blocked"}:
        import shutil

        await asyncio.to_thread(shutil.rmtree, root.parent, ignore_errors=True)
    return {"status": state}
