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
from .evidence import (
    Candidate,
    decision,
    files,
    held,
    inspection,
    now,
    owner,
    profile_hash,
    scope,
    stage,
)

JOB = "skill_inspect.v1"
CLOSED = {"committed", "expired", "canceled", "rejected", "failed", "blocked"}


def conflict(code="stale"):
    return AppError(code, "검사 결과가 달라졌습니다. 새 결과를 확인해 주세요.", 409)


async def audit(db, row, event, actor=None):
    if event in ("held", "hold_released") or (row.target_id and event == "committed"):
        from .notices import status

        await status(db, row, "held" if event == "held" else "hold_released")
    await audit_service.record_event(
        db,
        actor_type="user" if actor else "system",
        actor_user_id=actor,
        action=f"skill.{event}" if event in {"held", "hold_released"} else f"skill_intake.{event}",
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


async def serialize_source(db, ctx, source):
    """Serialize deduplication through submit's commit across API processes."""
    from sqlalchemy import text

    from app.database import is_postgres

    if is_postgres(db):
        lock = int(digest(["skill-intake", source, str(ctx.user_id)])[:15], 16)
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})


async def submit(
    db,
    ctx,
    key: str,
    source: str,
    body: bytes | SkillCreate | Skill,
    *,
    ref=None,
    external=None,
    pending=None,
    commit_now=True,
    scheduled=False,
    actor: UUID | None = None,
):
    await require_private_actor(db, ctx)
    await bind_org(db, ctx.tenant_id, ctx.org_id)
    rules = await policy.current(db, ctx.tenant_id)
    if not rules.accepts(source):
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
    if existing and pending is None:
        if existing.body_digest != request_digest:
            raise conflict("request_conflict")
        return existing
    row = pending or SkillIntake(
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
    if pending:
        row.source_ref = {"archive_sha256": archive_hash, **(ref or {})}
        row.expires_at = now() + timedelta(days=1)
    root = stage(row)
    root.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    root.mkdir(mode=0o755)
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
            from .evidence import require_revision

            try:
                original = files(body)
            except (PackageHashError, ValueError, OSError):
                raise held() from None
            await require_revision(db, body, original)
            for name, data in original:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            candidate = body
        elif isinstance(body, SkillCreate):
            parse_skill_md(body.content, require_metadata=True)
            (root / "SKILL.md").write_bytes(check_text(body.content))
            candidate = Candidate(
                name=body.name,
                slug=service.slugify(body.slug or body.name),
                description=body.description,
                version=body.version,
            )
        else:
            info = extract_package(body, root)
            md = validate(root)
            candidate = Candidate(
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
            candidate = external
        check_text(candidate.name + " " + (candidate.description or ""))
        scanner.profile(
            root,
            name=candidate.name,
            description=candidate.description,
            external={
                "credential_requirements": candidate.credential_requirements or [],
                "execution_profile": candidate.execution_profile or {},
            },
        )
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
            "required_connections": [
                v["key"]
                for v in candidate.credential_requirements or []
                if isinstance(v, dict) and v.get("required") and isinstance(v.get("key"), str)
            ],
        }
        if isinstance(body, Skill):
            from .owner_check import WAITING, waiting_changes

            if changes := await waiting_changes(
                db, body, content_hash=row.content_hash, profile_digest=row.profile_digest
            ):
                row.source_ref = {**row.source_ref, WAITING: changes}
        db.add(row)
        await enqueue(db, ctx, row)
        if row.target_id and rules.mode == "enforce":
            previous = await db.scalar(
                select(SkillIntake)
                .join(SkillInstallation, SkillIntake.id == SkillInstallation.intake_id)
                .where(SkillInstallation.skill_id == row.target_id)
                .order_by(
                    (SkillInstallation.revision_id == row.revision_id).desc(),
                    SkillInstallation.created_at.desc(),
                )
                .limit(1)
            )
            if previous:
                if (previous.tenant_id, previous.org_id) != (ctx.tenant_id, ctx.org_id):
                    raise held()
                row.source_ref = {
                    **row.source_ref,
                    "origin": previous.source_ref.get("origin", previous.source),
                    **{
                        key: previous.source_ref[key]
                        for key in ("repo", "commit", "path")
                        if key in previous.source_ref
                    },
                }
            link = await installation(db, row, body)
            if (
                scheduled
                and isinstance(body, Skill)
                and not rules.rescan_auto_hold
                and not settings.personal_docker
                and link.hold_state == "active"
            ):
                from .evidence import verify

                try:
                    prior = await verify(db, ctx, body, required=True)
                except AppError:
                    prior = None
                if (
                    prior
                    and prior.execution_tree_hash == row.content_hash
                    and prior.profile_digest == row.profile_digest
                ):
                    row.source_ref = {**row.source_ref, "renewal_of": str(link.intake_id)}
            link.grace_until = None
            link.hold_state = "pending"
            link.intake_id = row.id
            link.inspection_id = None
            link.confirmed_at = None
        await audit(db, row, "received", actor or ctx.user_id)
        if commit_now:
            await db.commit()
    except BaseException as exc:
        from sqlalchemy.exc import IntegrityError

        shutil.rmtree(root if pending else root.parent, ignore_errors=True)
        if isinstance(exc, IntegrityError) and commit_now:
            await db.rollback()
            await bind_org(db, ctx.tenant_id, ctx.org_id)
            replay = await db.scalar(select(SkillIntake).filter_by(**scope(ctx), key=request_key))
            if replay and replay.body_digest == request_digest:
                return replay
            raise conflict("request_conflict") from None
        if isinstance(exc, (OSError, ValueError, PackageHashError)):
            raise AppError(
                "invalid_package", "스킬 파일과 실행 설정을 확인해 주세요.", 422
            ) from None
        raise
    return row


async def installation(db, row, skill):
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(skill_id=skill.id, revision_id=skill.current_revision_id)
        .with_for_update()
    )
    if link and owner(link) != owner(row):
        if (link.tenant_id, link.org_id) != (row.tenant_id, row.org_id):
            raise held()
        link.user_id = row.user_id
        link.intake_id = row.id
        link.inspection_id = None
        link.decision_digest = None
        link.hold_state = "pending"
        link.grace_until = link.confirmed_at = None
        await db.flush()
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


async def _review_matches(db, row, decision_digest):
    from app.models.approval_request import ApprovalRequest

    if not row.approval_id or row.state == "approved" and row.approved_digest != decision_digest:
        return False
    match = await db.scalar(
        select(ApprovalRequest.id).filter_by(
            id=row.approval_id,
            skill_intake_id=row.id,
            tenant_id=row.tenant_id,
            org_id=row.org_id,
            requester_user_id=row.user_id,
            subject_user_id=row.user_id,
            kind="skill_intake_review",
            status="pending" if row.state == "awaiting_review" else "approved",
            args_digest=decision_digest,
        )
    )
    return match is not None


def overwrites_installation(row):
    return (
        row.source == "marketplace"
        and row.source_ref["market"]["install_mode"] == "overwrite_existing"
    )


async def view(db, row):
    job = await db.get(Job, row.job_id) if row.job_id else None
    state = row.state
    if state not in CLOSED and utc(row.expires_at) <= now():
        state = "expired"
    if state == "inspecting" and job and job.state in ("failed", "canceled"):
        state = "retry_required"
    values = {
        "candidates": row.source_ref.get("candidates", []) if state == "selecting" else [],
        "error_code": "multiple_skills" if state == "selecting" else None,
        "retryable": state == "retry_required",
        "progress": job.progress if job else None,
    }
    if state not in CLOSED and row.source_ref.get("owner_check"):
        from .owner_check import REPLACES, describe

        skill_id = row.target_id or UUID(row.source_ref[REPLACES])
        values["owner_check"] = await describe(db, skill_id, row.source_ref["owner_check"])
    actions = []
    rules = None
    if row.inspection_id:
        try:
            item = await inspection(db, row)
            rules = await policy.current(db, row.tenant_id)
            values.update(decision(row, item, rules))
            if state in ("awaiting_review", "approved") and not await _review_matches(
                db, row, values["decision_digest"]
            ):
                state = "retry_required"
            values["sandbox_status"] = "enabled" if settings.skill_sandbox_enabled else "disabled"
            values["approval_expires_at"] = row.expires_at if row.approval_id else None
            values["inspection_id"] = item.id
            values["profile_digest"] = item.profile_digest
            values["content_hash"] = item.content_hash
            values["fingerprint"] = item.fingerprint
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
                environment=item.report.get("environment", []),
                allowed_tools=item.report.get("allowed_tools", []),
                findings=issues[:200],
                truncated=len(issues) > 200,
                total_findings=len(issues),
            )
            values["report_digest"] = item.report_digest
            if state in ("ready", "approved") and not rules.stopped and rules.mode == "enforce":
                action = {
                    "review": "review-request",
                    "confirm": "confirm_and_commit",
                    "allow": "commit",
                }.get(values["decision"])
                if action == "commit" and overwrites_installation(row):
                    action = "confirm_and_commit"
                if action:
                    actions.append(
                        "unpack-to-draft"
                        if action in ("commit", "confirm_and_commit")
                        and row.source_ref.get("purpose") == "draft"
                        else action
                    )
        except AppError:
            if state not in CLOSED:
                state = "retry_required"
    if state in ("retry_required", "selecting"):
        if rules is None:
            try:
                rules = await policy.current(db, row.tenant_id)
            except AppError:
                rules = None
        enabled = rules is not None and rules.accepts(row.source)
        values["retryable"] = enabled and state == "retry_required"
        if enabled:
            actions.append("select" if state == "selecting" else "retry")
    if state not in CLOSED:
        actions.append("cancel")
    return {
        "id": row.id,
        "state": state,
        "job_state": job.state if job else None,
        "allowed_actions": actions,
        "source": {
            "kind": row.source,
            **(
                {
                    "install_mode": row.source_ref["market"]["install_mode"],
                    "market_version": row.source_ref.get("market_version"),
                    "installed_id": row.source_ref.get("installed_id"),
                }
                if row.source == "marketplace"
                else {}
            ),
            **{
                k: row.source_ref.get(k)
                for k in (
                    "name",
                    "version",
                    "count",
                    "size",
                    "commit",
                    "required_connections",
                    "origin",
                    "repo",
                    "path",
                )
            },
        },
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "approval_request_id": row.approval_id,
        "result": row.result if row.state == "committed" else None,
        **values,
    }


async def matches_installation(db, skill, row, item):
    from .evidence import require_revision

    if owner(skill) != owner(row) or profile_hash(skill) != item.profile_digest:
        return False
    try:
        current = files(skill)
        await require_revision(db, skill, current)
        return digest_package_files(current) == row.content_hash
    except (AppError, OSError, ValueError, PackageHashError):
        return False


async def confirm(
    db, ctx, row, proof, authz, user, *, unpack=False, commit_now=True, managed_agent_id=None
):
    if managed_agent_id is not None and (
        row.source != "marketplace" or commit_now or proof.confirmed or row.target_id
    ):
        raise conflict()
    if unpack != (row.source_ref.get("purpose") == "draft"):
        raise conflict()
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
    if outcome["decision_digest"] != proof.decision_digest or (
        row.state == "approved" and not await _review_matches(db, row, proof.decision_digest)
    ):
        raise conflict("decision_changed")
    if outcome["decision"] != "allow" or (overwrites_installation(row) and not proof.confirmed):
        raise held()
    try:
        entries = list(manifest(stage(row), settings.skill_max_package_bytes))
    except (OSError, ValueError, PackageHashError):
        raise conflict() from None
    if digest_package_files(entries) != row.content_hash:
        raise conflict()
    if row.source == "github":
        from .github import public

        await registration.admit(db, ctx, "skill")
        await public(rules, row.source_ref["repo"])
    if row.source == "attachment":
        from . import attachments

        await attachments.read(
            db,
            ctx,
            attachments.Attachment.model_validate(row.source_ref["attachment"]),
            staged_hash=row.source_ref["archive_sha256"],
        )
        if unpack:
            return await attachments.unpack(db, ctx, row, entries, proof)
    created = None
    extra = {}
    review_plan = market_installation = None
    if row.source == "marketplace":
        from .sources import Market, market

        skill, created, extra, review_plan, market_installation = await market(
            db,
            ctx,
            user,
            authz,
            Market.model_validate(row.source_ref["market"]),
            apply=row,
            managed_agent_id=managed_agent_id,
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
    from app.authz.resource_lifecycle import LifecycleChange

    if not isinstance(skill, Skill) or (
        created is not None and not isinstance(created, LifecycleChange)
    ):
        raise conflict()
    if not await matches_installation(db, skill, row, item):
        raise conflict()
    if row.source_ref.get("owner_check") and not row.target_id:
        from .owner_check import confirm_replacement

        await confirm_replacement(db, skill)
    link = await installation(db, row, skill)
    if link.intake_id != row.id:
        if row.source != "marketplace" or link.hold_state != "active":
            raise conflict()
        link.intake_id = row.id
    link.inspection_id = item.id
    link.hold_state = "active"
    link.grace_until = None
    link.decision_digest = proof.decision_digest
    link.confirmed_at = now()
    row.state = "committed"
    row.result = {
        **extra,
        "kind": skill.kind,
        "skill_id": str(skill.id),
        "revision_id": str(skill.current_revision_id),
        "installation_id": str(link.id),
        "policy_version": outcome["policy_version"],
        "decision_digest": proof.decision_digest,
        "report_digest": proof.report_digest,
    }
    if review_plan and market_installation:
        from app.marketplace.installation_pins import complete_skill

        await db.flush()
        await complete_skill(db, ctx, review_plan, market_installation, skill)
    elif row.source == "marketplace" and not review_plan:
        from app.skills.catalog_bindings import bind_declared_tools

        await bind_declared_tools(db, skill, ctx.user_id)
    await audit(db, row, "committed", ctx.user_id)
    if commit_now:
        await db.commit()
        shutil.rmtree(stage(row).parent, ignore_errors=True)
    return row.result, created


async def legacy_submission(db, ctx, request, source, body):
    rules = await policy.current(db, ctx.tenant_id)
    if rules.stopped:
        raise held()
    if rules.mode == "enforce":
        row = await submit(
            db, ctx, request.headers.get("Idempotency-Key") or str(uuid4()), source, body
        )
        raise AppError(
            "intake_required",
            "검사 결과를 확인한 뒤 설치해 주세요.",
            409,
            details={"intake_id": str(row.id)},
        )


async def revision_changed(db, skill, *, actor, initial=False):
    if not skill.tenant_id or not skill.org_id or not skill.user_id:
        return
    rules = await policy.current(db, skill.tenant_id)
    if rules.stopped or "existing" not in rules.sources or rules.mode == "off":
        return
    if initial and rules.mode != "observe":
        return
    ctx = OrgContext(skill.org_id, skill.tenant_id, skill.user_id)
    row = await submit(
        db,
        ctx,
        f"revision/{skill.current_revision_id}",
        "existing",
        skill,
        commit_now=False,
        actor=actor,
    )
    if rules.mode == "enforce":
        await audit(db, row, "held", actor)


async def inspected_existing(db, ctx, row, outcome, item):
    if not row.target_id:
        return
    skill = await db.scalar(
        select(Skill).filter_by(id=row.target_id, **scope(ctx)).with_for_update()
    )
    if not skill or skill.current_revision_id != row.revision_id:
        row.state = "expired"
        return
    link = await installation(db, row, skill)
    if link.intake_id != row.id:
        row.state = "expired"
        return
    if (
        row.source_ref.get("renewal_of")
        and outcome["decision"] == "confirm"
        and outcome["decision_reasons"] == ["caution"]
        and row.generation == 1
    ):
        from .evidence import prior_evidence

        rules = await policy.current(db, ctx.tenant_id)
        try:
            previous, old = await prior_evidence(db, link, row, rules)
            if decision(previous, old, rules)["verdict"] == "safe":
                link.hold_state = "grace"
                link.grace_until = min(
                    utc(old.expires_at), utc(row.expires_at), now() + timedelta(hours=24)
                )
        except AppError:
            pass
    if outcome["decision"] in ("block", "review"):
        link.hold_state = "held"
    if outcome["decision"] != "allow":
        return
    if not await matches_installation(db, skill, row, item):
        link.hold_state = "held"
        link.grace_until = None
        row.state = "expired"
        await audit(db, row, "held")
        return
    link.inspection_id = item.id
    link.hold_state = "active"
    link.grace_until = None
    link.confirmed_at = now()
    link.decision_digest = outcome["decision_digest"]
    row.state = "committed"
    row.result = {
        "skill_id": str(skill.id),
        "revision_id": str(skill.current_revision_id),
        "installation_id": str(link.id),
        "policy_version": outcome["policy_version"],
        "kind": skill.kind,
        "decision_digest": link.decision_digest,
        "report_digest": item.report_digest,
    }
    await audit(db, row, "hold_released")


async def purge(db):
    from sqlalchemy import or_

    from app.models.approval_request import ApprovalRequest
    from app.models.skill_intake import SkillInspection

    cutoff = now()
    rows = list(
        await db.scalars(
            select(SkillIntake)
            .where(SkillIntake.expires_at <= cutoff, SkillIntake.state != "expired")
            .order_by(SkillIntake.expires_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        if row.job_id:
            job = await db.get(Job, row.job_id, with_for_update=True)
            if job and not jobs.is_finished(job.state):
                await jobs.request_cancel(db, job)
                continue
        if row.approval_id:
            approval = await db.get(ApprovalRequest, row.approval_id, with_for_update=True)
            if approval and approval.status == "pending":
                approval.status = "expired"
        root = stage(row).parent
        from contextlib import suppress

        if row.state == "uploaded" and row.source == "attachment_file":
            import asyncio

            def matches(path, expected):
                with path.open("rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest() == expected

            with suppress(FileNotFoundError):
                if await asyncio.to_thread(matches, root / "upload", row.content_hash):
                    row.source_ref = {**row.source_ref, "auto_purged": True}
        with suppress(FileNotFoundError):
            shutil.rmtree(root)
        if row.state == "committed":
            row.expires_at = cutoff + timedelta(days=30)
        else:
            if row.state not in CLOSED and row.source != "attachment_file":
                from .notices import status

                await status(db, row, "expired")
            row.state = "expired"
    await db.flush()
    linked = (
        select(SkillInstallation.id)
        .where(SkillInstallation.inspection_id == SkillInspection.id)
        .exists()
    )
    stale = (
        select(SkillInspection)
        .join(SkillIntake, SkillIntake.id == SkillInspection.intake_id)
        .where(
            ~linked,
            SkillInspection.updated_at <= cutoff - timedelta(days=30),
            or_(
                SkillIntake.generation > SkillInspection.generation,
                (SkillIntake.state.in_(CLOSED))
                & (SkillIntake.expires_at <= cutoff - timedelta(days=30)),
                (SkillIntake.state == "committed")
                & (SkillInspection.expires_at <= cutoff - timedelta(days=30)),
            ),
        )
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    for item in await db.scalars(stale):
        await db.delete(item)
    from .maintenance import expire_evaluation_payloads

    await expire_evaluation_payloads(db, cutoff)
    await db.commit()
