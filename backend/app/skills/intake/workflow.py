from __future__ import annotations

import hashlib
import io
import shutil
import zipfile
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import registration
from app.authz.execution_access import utc
from app.authz.execution_mode import bind_org
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.skill_access import skill_created
from app.config import settings
from app.exceptions import AppError
from app.jobs import service as jobs
from app.models.job import Job
from app.models.skill import Skill
from app.models.skill_intake import SkillInstallation, SkillIntake
from app.schemas.skill import SkillCreate
from app.services import audit_service, skill_revision_mutations
from app.services.execution_contract.identity import digest
from app.services.skill_evaluation_auto_preparation import prepare_skill_evaluation_set_best_effort
from app.skills import service
from app.skills.creation import PackageSkillCreation, TextSkillCreation
from app.skills.inspector import parse_skill_md
from app.skills.package_hash import PackageHashError, digest_package_files, manifest
from app.skills.packager import extract_package
from app.skills.staging import check_text, validate

from . import policy, scanner
from .evidence import decision, files, held, inspection, now, owner, profile_hash, scope, stage

JOB = "skill_inspect.v1"
CLOSED = {"committed", "expired", "canceled", "rejected", "failed", "blocked"}


def conflict(code="stale"):
    return AppError(code, "검사 결과가 달라졌습니다. 새 결과를 확인해 주세요.", 409)


async def audit(db, row, event, actor=None):
    await audit_service.record_event(
        db,
        actor_type="user" if actor else "system",
        actor_user_id=actor,
        action=f"skill_intake.{event}",
        target_type="skill_intake",
        target_id=row.id,
        owner_user_id=row.user_id,
        outcome="success",
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        metadata={
            "state": row.state,
            "inspection_id": str(row.inspection_id),
            "generation": row.generation,
        },
    )


async def load(db: AsyncSession, ctx: OrgContext, key: UUID, *, lock=False) -> SkillIntake:
    await require_private_actor(db, ctx)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    query = (
        select(SkillIntake)
        .filter_by(id=key, **scope(ctx))
        .execution_options(populate_existing=True)
    )
    row = await db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise AppError("not_found", "반입 요청을 찾을 수 없습니다.", 404)
    return row


def pack(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in entries:
            archive.writestr(zipfile.ZipInfo(name), body, compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


async def enqueue(db, ctx, row):
    row.generation += 1
    row.state = "inspecting"
    row.inspection_id = None
    row.approved_digest = None
    await db.flush()
    job = await jobs.enqueue(
        db,
        ctx,
        jobs.EnqueueRequest(
            type=JOB,
            payload={"id": str(row.id), "generation": row.generation},
            resource_id=str(row.id),
            idempotency_key=f"{row.id}/{row.generation}",
            max_attempts=2,
        ),
        actor_id=ctx.user_id,
    )
    row.job_id = job.id
    await db.flush()


async def submit(
    db, ctx, key: str, source: str, body: bytes | SkillCreate | Skill, *, ref=None, external=None
):
    await require_private_actor(db, ctx)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    rules = await policy.current(db, ctx.tenant_id)
    if rules.stopped or rules.mode == "off" or source not in rules.sources:
        raise AppError("source_disabled", "현재 이 경로로 스킬을 추가할 수 없습니다.", 403)
    if not isinstance(body, Skill):
        await registration.admit(db, ctx, "skill")
    if not key.strip() or len(key) > 200:
        raise AppError("invalid_key", "요청 키를 확인해 주세요.", 422)
    request_key = digest(["submit", key])
    archive_hash = hashlib.sha256(body).hexdigest() if isinstance(body, bytes) else None
    content = (
        archive_hash
        if isinstance(body, bytes)
        else body.model_dump()
        if isinstance(body, SkillCreate)
        else [str(body.id), str(body.current_revision_id)]
    )
    request_digest = digest([source, ref, content])
    existing = await db.scalar(
        select(SkillIntake).filter_by(**scope(ctx), key=request_key).with_for_update()
    )
    if existing:
        if existing.body_digest != request_digest:
            raise conflict("request_conflict")
        return existing
    row = SkillIntake(
        id=uuid4(),
        **scope(ctx),
        key=request_key,
        body_digest=request_digest,
        source=source,
        source_ref={"archive_sha256": archive_hash, **(ref or {})},
        generation=0,
        state="receiving",
        expires_at=now() + timedelta(days=1),
    )
    root = stage(row)
    root.mkdir(parents=True)
    try:
        if isinstance(body, Skill):
            if owner(body) != scope(ctx):
                raise held()
            if not body.current_revision_id:
                await skill_revision_mutations.prepare_mutation_parent(
                    db, skill=body, user_id=ctx.user_id
                )
            row.target_id = body.id
            row.revision_id = body.current_revision_id
            for name, data in files(body):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            candidate = body
        elif isinstance(body, SkillCreate):
            parse_skill_md(body.content, require_metadata=True)
            (root / "SKILL.md").write_bytes(check_text(body.content))
            candidate = Skill(
                name=body.name,
                slug=service.slugify(body.slug or body.name),
                description=body.description,
                version=body.version,
            )
        else:
            info = extract_package(body, root)
            md = validate(root)
            candidate = Skill(
                name=info.name,
                slug=service.slugify(info.name),
                description=info.description,
                version=info.version,
                credential_requirements=md.get("credential_requirements"),
                execution_profile=md.get("execution_profile"),
            )
        if external is not None:
            if source == "builder":
                external.description = candidate.description
                external.version = candidate.version
            scanner.profile(
                root,
                name=external.name,
                description=external.description,
                external={
                    "credential_requirements": external.credential_requirements or [],
                    "execution_profile": external.execution_profile or {},
                },
            )
            candidate = external
        check_text(candidate.name + " " + (candidate.description or ""))
        validate(root)
        row.profile_digest = profile_hash(candidate)
        entries = list(manifest(root, settings.skill_max_package_bytes))
        row.content_hash = digest_package_files(entries)
        row.source_ref = {
            **row.source_ref,
            "name": candidate.name,
            "description": candidate.description,
            "slug": candidate.slug,
            "version": candidate.version,
            "count": len(entries),
            "size": sum(len(v) for _, v in entries),
            "profile": candidate.execution_profile or {},
        }
        db.add(row)
        await enqueue(db, ctx, row)
        if row.target_id:
            link = await installation(db, row, body)
            link.hold_state = "pending"
            link.intake_id = row.id
            link.inspection_id = None
            link.confirmed_at = None
        await audit(db, row, "received", ctx.user_id)
        await db.commit()
    except BaseException as exc:
        shutil.rmtree(root.parent, ignore_errors=True)
        if isinstance(exc, (OSError, ValueError, PackageHashError)):
            raise AppError(
                "invalid_package", "스킬 파일과 실행 설정을 확인해 주세요.", 422
            ) from None
        raise
    return row


async def installation(db, row, skill):
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(**owner(row), skill_id=skill.id, revision_id=skill.current_revision_id)
        .with_for_update()
    )
    if not link:
        link = SkillInstallation(
            **owner(row),
            skill_id=skill.id,
            revision_id=skill.current_revision_id,
            intake_id=row.id,
            hold_state="pending",
        )
        db.add(link)
        await db.flush()
    return link


async def view(db, row):
    job = await db.get(Job, row.job_id) if row.job_id else None
    state = row.state
    if state not in CLOSED and utc(row.expires_at) <= now():
        state = "expired"
    values = {}
    actions = []
    if row.inspection_id:
        try:
            item = await inspection(db, row)
            rules = await policy.current(db, row.tenant_id)
            values = decision(row, item, rules)
            issues = sorted(
                item.report["findings"],
                key=lambda f: (scanner.SEVERITY.index(f["severity"]), f["file"]),
            )
            values["inspection"] = {
                k: item.report[k]
                for k in (
                    "score",
                    "complete",
                    "missing_checks",
                    "scripts",
                    "domains",
                    "shell",
                    "recommendation",
                )
            }
            values["inspection"].update(
                findings=issues[:200], truncated=len(issues) > 200, total_findings=len(issues)
            )
            values["report_digest"] = item.report_digest
            if state in ("ready", "approved") and not rules.stopped and rules.mode == "enforce":
                action = {
                    "review": "review-request",
                    "confirm": "confirm_and_commit",
                    "allow": "commit",
                }.get(values["decision"])
                if action:
                    actions.append(action)
        except AppError:
            if state not in CLOSED:
                state = "retry_required"
    if state == "retry_required":
        actions.append("retry")
    if state not in CLOSED:
        actions.append("cancel")
    return {
        "id": row.id,
        "state": state,
        "job_state": job.state if job else None,
        "allowed_actions": actions,
        "source": {
            "kind": row.source,
            **{k: row.source_ref.get(k) for k in ("name", "version", "count", "size", "commit")},
        },
        "expires_at": row.expires_at,
        "approval_request_id": row.approval_id,
        "result": row.result,
        **values,
    }


async def confirm(db, ctx, row, proof, authz, user):
    if row.state == "committed":
        if (
            row.result
            and proof.decision_digest == row.result["decision_digest"]
            and proof.report_digest == row.result["report_digest"]
        ):
            return row.result, None
        raise conflict()
    if row.state not in ("ready", "approved") or utc(row.expires_at) <= now():
        raise conflict()
    item = await inspection(db, row)
    rules = await policy.current(db, row.tenant_id)
    if rules.mode != "enforce" or rules.stopped:
        raise held()
    outcome = decision(row, item, rules, proof.decision_digest if proof.confirmed else None)
    if proof.report_digest != item.report_digest:
        raise conflict()
    if outcome["decision_digest"] != proof.decision_digest:
        raise conflict("decision_changed")
    if outcome["decision"] != "allow":
        raise held()
    entries = list(manifest(stage(row), settings.skill_max_package_bytes))
    if digest_package_files(entries) != row.content_hash:
        raise conflict()
    created = None
    extra = {}
    if row.source == "marketplace":
        from .sources import Market, market

        skill, created, extra = await market(
            db, ctx, user, authz, Market.model_validate(row.source_ref["market"]), apply=row
        )
    elif row.source == "builder":
        from .sources import Builder, draft

        skill, created, extra = await draft(
            db, ctx, authz, Builder.model_validate(row.source_ref["builder"]), apply=row
        )
    elif row.target_id:
        skill = await db.scalar(
            select(Skill)
            .filter_by(id=row.target_id, **scope(ctx))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not skill or skill.current_revision_id != row.revision_id:
            raise conflict()
    else:
        ref = row.source_ref
        if row.source == "text":
            skill = await service.create_text_skill(
                db,
                TextSkillCreation(
                    ref["name"],
                    ref["slug"],
                    ref["description"],
                    dict(entries)["SKILL.md"].decode(),
                    ref["version"],
                ),
                ctx,
            )
        else:
            skill = await service.create_package_skill(db, PackageSkillCreation(pack(entries)), ctx)
        created = await skill_created(db, authz, skill)
        await skill_revision_mutations.create_initial_revision(
            db, skill=skill, user_id=ctx.user_id, metadata_json={"intake_id": str(row.id)}
        )
        await prepare_skill_evaluation_set_best_effort(
            db=db,
            skill=skill,
            user_id=ctx.user_id,
            source_kind="package_import",
            allow_llm_generation=False,
        )
    if (
        profile_hash(skill) != item.profile_digest
        or digest_package_files(files(skill)) != row.content_hash
    ):
        raise conflict()
    link = await installation(db, row, skill)
    if link.intake_id != row.id:
        if row.source != "marketplace" or link.hold_state != "active":
            raise conflict()
        link.intake_id = row.id
    link.inspection_id = item.id
    link.hold_state = "active"
    link.decision_digest = proof.decision_digest
    link.confirmed_at = now()
    row.state = "committed"
    row.result = {
        **extra,
        "kind": skill.kind,
        "skill_id": str(skill.id),
        "revision_id": str(skill.current_revision_id),
        "installation_id": str(link.id),
        "decision_digest": proof.decision_digest,
        "report_digest": proof.report_digest,
    }
    await audit(db, row, "committed", ctx.user_id)
    await db.commit()
    shutil.rmtree(stage(row).parent, ignore_errors=True)
    return row.result, created
