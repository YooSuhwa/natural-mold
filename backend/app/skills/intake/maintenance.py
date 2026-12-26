"""One pass per scheduler hour. Discovery sees IDs only. Recheck as the owner."""

import logging
from datetime import timedelta

from sqlalchemy import and_, or_, select

from app.authz.org_context import OrgContext
from app.authz.skill_intake_scope import installed_parent, revision_parent
from app.exceptions import AppError
from app.models.organization import Tenant
from app.models.skill import Skill
from app.models.skill_intake import SkillInspection, SkillInstallation, SkillIntake

from . import policy, scanner, workflow
from .evidence import now, scope


async def eligible_companies(platform, *, observe=False):
    from app.authz.notifications import Target, notify
    from app.models.organization import TenantRoleGrant

    eligible = []
    for tenant_id in await platform.scalars(select(Tenant.id).filter_by(status="active")):
        try:
            rules = await policy.current(platform, tenant_id)
        except AppError:
            admins = await platform.scalars(
                select(TenantRoleGrant.user_id).filter_by(tenant_id=tenant_id, role="admin")
            )
            await notify(
                platform,
                kind="skill.inspection",
                recipients=admins,
                tenant_id=tenant_id,
                org_id=None,
                target=Target("skill_policy", tenant_id),
                payload={"status": "invalid_policy"},
            )
            await platform.commit()
            continue
        if (
            (rules.mode == "enforce" or observe and rules.mode == "observe")
            and not rules.stopped
            and "existing" in rules.sources
        ):
            eligible.append(tenant_id)
    return eligible


async def backfill(platform, session_for):
    eligible = await eligible_companies(platform)
    if not eligible:
        return 0
    from sqlalchemy import case

    versions = {key: (await policy.current(platform, key)).version for key in eligible}
    fingerprint = scanner.fingerprint()
    pending = (
        select(SkillIntake.id)
        .correlate(Skill)
        .where(
            SkillIntake.target_id == Skill.id, SkillIntake.created_at > now() - timedelta(hours=1)
        )
        .exists()
    )
    query = (
        select(Skill.id, Skill.org_id, Skill.tenant_id, Skill.user_id, Skill.current_revision_id)
        .outerjoin(
            SkillInstallation,
            installed_parent(),
        )
        .outerjoin(SkillInspection, SkillInstallation.inspection_id == SkillInspection.id)
        .outerjoin(SkillIntake, SkillIntake.id == SkillInstallation.intake_id)
        .where(
            Skill.tenant_id.in_(eligible),
            Skill.org_id.is_not(None),
            Skill.user_id.is_not(None),
            ~pending,
            or_(
                SkillInstallation.id.is_(None),
                and_(
                    SkillInstallation.hold_state == "grace", SkillInstallation.grace_until <= now()
                ),
                and_(
                    SkillInstallation.hold_state == "active",
                    or_(
                        SkillInspection.expires_at <= now() + timedelta(hours=48),
                        SkillInspection.fingerprint != fingerprint,
                        SkillIntake.result["policy_version"].as_integer().is_(None),
                        SkillIntake.result["policy_version"].as_integer()
                        != case(versions, value=Skill.tenant_id),
                    ),
                ),
            ),
        )
        .order_by(Skill.id)
        .limit(60)
    )
    targets = (await platform.execute(query)).all()
    await platform.commit()
    count = 0
    for key, org, company, user, revision in targets:
        ctx = OrgContext(org, company, user)
        try:
            async with session_for(ctx) as db:
                skill = await db.scalar(
                    select(Skill).filter_by(id=key, **scope(ctx)).with_for_update()
                )
                if not skill or skill.current_revision_id != revision:
                    continue
                await workflow.submit(
                    db,
                    ctx,
                    f"scheduled/{key}/{revision}/{fingerprint}/{versions[company]}/{now().date()}",
                    "existing",
                    skill,
                    scheduled=True,
                )
                count += 1
        except Exception:
            logging.getLogger(__name__).warning("Reinspection deferred for skill %s", key)
    return count


async def sweep_abandoned(platform):
    """Reclaim untracked staging roots after a crash, from the retention leader only."""
    import asyncio
    import shutil
    from pathlib import Path
    from uuid import UUID

    from app.config import settings

    cutoff = (now() - timedelta(hours=23)).timestamp()
    tenants = (await asyncio.to_thread(Path(settings.data_root).resolve)) / "tenants"
    if tenants.is_symlink():
        return 0
    count = 0
    for tenant in await platform.scalars(select(Tenant.id)):
        company = tenants / str(tenant)
        root = company / "skill-intake"
        if company.is_symlink() or root.is_symlink() or not root.is_dir():
            continue
        candidates = {}
        for path in root.iterdir():
            try:
                uid = UUID(path.name)
                if (
                    path.name == str(uid)
                    and not path.is_symlink()
                    and path.is_dir()
                    and path.stat().st_mtime <= cutoff
                ):
                    candidates[uid] = path
            except (ValueError, FileNotFoundError):
                continue
        ids = list(candidates)
        for start in range(0, len(ids), 250):
            batch = ids[start : start + 250]
            keep = set(
                await platform.scalars(
                    select(SkillIntake.id).where(
                        SkillIntake.tenant_id == tenant,
                        SkillIntake.id.in_(batch),
                        SkillIntake.state.not_in(workflow.CLOSED),
                    )
                )
            )
            for uid in set(batch) - keep:
                path = candidates[uid]
                if not path.is_symlink() and path.is_dir() and path.stat().st_mtime <= cutoff:
                    await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)
                    count += int(not path.exists())
    return count


def _archive_record(revision, skill):
    from .archive import checked_archive

    result = {"version": 1, "checked_at": now().isoformat(), "state": "recovery_required"}
    try:
        _, tree = checked_archive(revision, skill)
        result.update(state="preserved", execution_tree_hash=tree)
    except AppError:
        pass
    return result


async def inventory_revisions(platform, *, refresh=False):
    """Catalogue even unreferenced versions. Never infer a revision from a timestamp."""
    import asyncio

    from app.models.skill_revision import SkillRevision

    eligible = await eligible_companies(platform, observe=True)
    if not eligible:
        return 0
    checked = SkillRevision.metadata_json["intake_archive"]["checked_at"].as_string()
    query = (
        select(SkillRevision, Skill)
        .join(Skill, revision_parent())
        .where(
            Skill.org_id.is_not(None),
            Skill.tenant_id.is_not(None),
            Skill.tenant_id.in_(eligible),
            or_(Skill.current_revision_id.is_(None), Skill.current_revision_id != SkillRevision.id),
        )
        .order_by(checked.asc().nulls_first(), SkillRevision.id)
        .limit(60)
    )
    if not refresh:
        query = query.where(
            or_(checked.is_(None), checked < (now() - timedelta(days=7)).isoformat())
        )
    records = (await platform.execute(query)).all()
    count = 0
    for rev, skill in records:
        rules = await policy.current(platform, skill.tenant_id)
        if rules.mode == "off" or rules.stopped or "existing" not in rules.sources:
            continue
        record = await asyncio.to_thread(_archive_record, rev, skill)
        current = await platform.scalar(
            select(SkillRevision)
            .filter_by(
                id=rev.id,
                skill_id=skill.id,
                object_key=rev.object_key,
                content_hash=rev.content_hash,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if current:
            if (current.metadata_json or {}).get("snapshot_pruned"):
                record = {
                    "version": 1,
                    "checked_at": now().isoformat(),
                    "state": "recovery_required",
                }
            current.metadata_json = {**(current.metadata_json or {}), "intake_archive": record}
            count += 1
        await platform.commit()
    return count


async def erase_run_payload(db, ctx, run):
    from .evaluation_trials import expired_results, retained_payload, trial_query

    if run.kind == "agent":
        for trial in await db.scalars(
            trial_query(ctx, run.id).with_for_update().execution_options(populate_existing=True)
        ):
            trial.record = trial.files = trial.grade = None
            trial.scores = retained_payload(trial.scores)
            trial.checks = retained_payload(trial.checks)
    for name, value in expired_results(run).items():
        setattr(run, name, value)


async def expire_evaluation_payloads(db, cutoff, *, session_factory=None):
    from app.authz.skill_binding_scope import skill_child_parent
    from app.database import async_session, tenant_session
    from app.models.skill_evaluation import SkillEvaluationRun as Run
    from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet

    from .evaluation_trials import RETENTION, TERMINAL, owned_runs, utc_naive

    due = and_(
        Run.status.in_(TERMINAL),
        Run.completed_at <= utc_naive(cutoff) - RETENTION,
        or_(Run.kind == "agent", Run.run_config["v"].as_integer() == 2),
        Run.run_config["payload_expired"].as_boolean().is_distinct_from(True),
    )
    legacy = and_(
        Run.kind == "answer",
        Run.grader_prompt_version != "independent-5",
        Run.run_config["quote"]["prompt"].as_string().is_distinct_from("independent-5"),
    )
    for run in await db.scalars(
        select(Run)
        .where(due, legacy)
        .order_by(Run.completed_at, Run.id)
        .limit(100)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ):
        await erase_run_payload(db, None, run)
    targets = await db.execute(
        select(Run.id, Skill.org_id, Skill.tenant_id, Run.user_id)
        .join(Skill, skill_child_parent(Run))
        .join(EvaluationSet, EvaluationSet.id == Run.evaluation_set_id)
        .where(
            due,
            ~legacy,
            Skill.is_system.is_(False),
            Skill.org_id.is_not(None),
            Skill.tenant_id.is_not(None),
            skill_child_parent(EvaluationSet),
        )
        .order_by(Run.completed_at, Run.id)
        .limit(100)
    )
    groups = {}
    for run_id, org_id, tenant_id, user_id in targets:
        groups.setdefault(OrgContext(org_id, tenant_id, user_id), []).append(run_id)
    if not groups:
        return
    await db.commit()
    for ctx, ids in groups.items():
        async with tenant_session(ctx, maker=session_factory or async_session) as scoped:
            query = (
                select(Run)
                .where(due, ~legacy, Run.id.in_(ids), Run.id.in_(owned_runs(ctx)))
                .order_by(Run.id)
                .with_for_update(skip_locked=True)
            )
            for run in await scoped.scalars(query):
                await erase_run_payload(scoped, ctx, run)
            await scoped.commit()
