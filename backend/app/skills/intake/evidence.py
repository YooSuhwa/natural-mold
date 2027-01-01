"""D → A/B contract. A proof must be reconstructed at each boundary, never granted by a caller."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Decision, Pins, check_access, utc
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.config import settings
from app.exceptions import AppError
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import skills_on
from app.models.skill import Skill
from app.models.skill_intake import SkillInspection, SkillInstallation, SkillIntake
from app.models.skill_revision import SkillRevision
from app.services.execution_contract.identity import digest
from app.skills.package_hash import PackageHashError, digest_package_files, manifest
from app.skills.runtime_dict import to_runtime_dict
from app.storage.paths import resolve_company_data_path, tenant_relative

from . import policy, scanner


def now() -> datetime:
    return datetime.now(UTC)


def owner(row: SkillIntake | Skill | SkillInstallation | SkillInspection) -> dict:
    return {"org_id": row.org_id, "tenant_id": row.tenant_id, "user_id": row.user_id}


def scope(ctx: OrgContext) -> dict:
    return {"org_id": ctx.org_id, "tenant_id": ctx.tenant_id, "user_id": ctx.user_id}


def stage(row: SkillIntake) -> Path:
    return resolve_company_data_path(
        tenant_relative(row.tenant_id, f"skill-intake/{row.id}/pkg"), row.tenant_id
    )


def files(skill: Skill) -> list[tuple[str, bytes]]:
    if not skill.storage_path:
        raise ValueError("revision_unavailable")
    path = resolve_company_data_path(skill.storage_path, skill.tenant_id)
    if skill.kind == "text":
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 5 * 1024**2:
            raise ValueError("invalid_text_revision")
        return [("SKILL.md", path.read_bytes())]
    return list(manifest(path, settings.skill_max_package_bytes))


@dataclass(slots=True, kw_only=True)
class Candidate:
    """Transient scan metadata. Only the authorized install service creates a Skill."""

    name: str
    slug: str
    description: str | None = None
    version: str | None = None
    credential_requirements: list | None = None
    execution_profile: dict | None = None
    package_metadata: dict | None = None


def profile_hash(skill: Skill | Candidate) -> str:
    return digest(
        [
            1,
            skill.name,
            skill.description or "",
            skill.slug,
            skill.version,
            skill.execution_profile or {},
            skill.credential_requirements or [],
            (skill.package_metadata or {}).get("tool_dependencies", []),
        ]
    )


def invalid_material() -> AppError:
    return AppError("invalid_material", "평가 자료의 출처와 파일 형식, 크기를 확인해 주세요.", 422)


def held() -> AppError:
    return AppError("skill_held", "스킬 검사 결과가 유효하지 않습니다. 다시 검사해 주세요.", 409)


def matches_revision(revision: SkillRevision, entries: list[tuple[str, bytes]]) -> bool:
    import hashlib

    tree = digest_package_files(entries)
    expected = (revision.metadata_json or {}).get("execution_tree_hash")
    if expected is not None:
        return tree == expected
    return tree == revision.content_hash or (
        len(entries) == 1
        and entries[0][0] == "SKILL.md"
        and hashlib.sha256(entries[0][1]).hexdigest() == revision.content_hash
    )


async def require_revision(db, skill, entries):
    rev = await db.scalar(
        select(SkillRevision)
        .filter_by(id=skill.current_revision_id, skill_id=skill.id)
        .execution_options(populate_existing=True)
    )
    if not rev or rev.content_hash != skill.content_hash or not matches_revision(rev, entries):
        raise held()


async def inspection(db: AsyncSession, row: SkillIntake) -> SkillInspection:
    item = await db.scalar(
        select(SkillInspection)
        .filter_by(**owner(row), id=row.inspection_id, intake_id=row.id, generation=row.generation)
        .execution_options(populate_existing=True)
    )
    if (
        not item
        or utc(item.expires_at) <= now()
        or item.fingerprint != scanner.fingerprint()
        or item.content_hash != row.content_hash
        or item.profile_digest != row.profile_digest
        or item.report_digest != digest(item.report)
    ):
        raise held()
    return item


def decision(
    row: SkillIntake, item: SkillInspection, rules: policy.Policy, confirmed: str | None = None
) -> dict:
    bound = {
        "tenant_id": str(row.tenant_id),
        "org_id": str(row.org_id),
        "user_id": str(row.user_id),
        "source": row.source,
        "source_ref": row.source_ref,
        "intake": str(row.id),
        "target": str(row.target_id),
        "revision": str(row.revision_id),
        "content_hash": row.content_hash,
        "profile_digest": row.profile_digest,
        "inspection": str(item.id),
        "expires_at": utc(item.expires_at).isoformat(),
        "fingerprint": item.fingerprint,
    }
    return policy.decide(
        rules,
        item.report,
        bound,
        approved=row.approved_digest,
        confirmed=confirmed,
        personal=settings.personal_docker,
    )


@dataclass(frozen=True, slots=True)
class Evidence:
    installation_id: UUID
    skill_revision_id: UUID
    inspection_id: UUID
    source_version: str | None
    scanner_fingerprint: str
    profile_digest: str
    report_digest: str
    decision_digest: str
    execution_tree_hash: str
    intake_id: UUID
    expires_at: datetime = field(compare=False)
    hold_state: str = field(compare=False)

    @property
    def version_pin(self) -> str:
        return self.source_version or str(self.skill_revision_id)

    def plan(self) -> dict:
        return {
            "installation": [
                str(self.installation_id),
                self.source_version,
                self.execution_tree_hash,
            ],
            "inspection": {
                "skill_revision_id": str(self.skill_revision_id),
                "inspection_id": str(self.inspection_id),
                "scanner_fingerprint": self.scanner_fingerprint,
                "profile_digest": self.profile_digest,
                "report_digest": self.report_digest,
                "decision_digest": self.decision_digest,
            },
        }


async def prior_evidence(db, link, renewal, rules):
    if rules.rescan_auto_hold or settings.personal_docker or rules.mode != "enforce":
        raise held()
    previous = await db.scalar(
        select(SkillIntake)
        .filter_by(**owner(link), id=UUID(renewal.source_ref["renewal_of"]), state="committed")
        .execution_options(populate_existing=True)
    )
    if (
        not previous
        or not previous.result
        or previous.result.get("installation_id") != str(link.id)
        or previous.result.get("revision_id") != str(link.revision_id)
        or previous.content_hash != renewal.content_hash
        or previous.profile_digest != renewal.profile_digest
    ):
        raise held()
    item = await inspection(db, previous)
    result = decision(previous, item, rules, link.decision_digest)
    if result["decision"] != "allow" or result["decision_digest"] != link.decision_digest:
        raise held()
    return previous, item


async def verify(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    *,
    required: bool = False,
    publish: bool = False,
    evaluation_inputs: frozenset[str] = frozenset(),
) -> Evidence | None:
    from app.authz.execution_mode import bind_org

    await bind_org(db, ctx.tenant_id, ctx.org_id)
    rules = await policy.current(db, ctx.tenant_id)
    if rules.execution_stopped:
        raise held()
    if skill.tenant_id is not None and skill.tenant_id != ctx.tenant_id:
        raise held()
    if skill.org_id is not None and skill.org_id != ctx.org_id:
        raise held()
    if not required and rules.mode != "enforce":
        existing = await db.scalar(
            select(SkillInstallation.id)
            .filter_by(skill_id=skill.id, tenant_id=ctx.tenant_id, org_id=ctx.org_id)
            .limit(1)
        )
        if existing:
            from .without_review import require_not_refused

            await require_private_actor(db, ctx)
            await require_not_refused(db, skill, rules, publish=publish)
        return None
    await require_private_actor(db, ctx)
    if (skill.tenant_id, skill.org_id) != (
        ctx.tenant_id,
        ctx.org_id,
    ) or not skill.current_revision_id:
        raise held()
    if not skills_on(
        await resolve_tool_risk(db, ctx.tenant_id, "standard"), [to_runtime_dict(skill)]
    ):
        raise held()
    if skill.is_system:
        from .catalog import require_original

        await require_original(db, skill.source_marketplace_version_id)
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(**owner(skill), skill_id=skill.id, revision_id=skill.current_revision_id)
        .execution_options(populate_existing=True)
    )
    if not link or link.hold_state not in ("active", "grace"):
        raise held()
    row = await db.scalar(
        select(SkillIntake)
        .filter_by(
            **owner(skill),
            id=link.intake_id,
            state="ready" if link.hold_state == "grace" else "committed",
        )
        .execution_options(populate_existing=True)
    )
    if not row:
        raise held()
    renewal_expiry = None
    if link.hold_state == "grace":
        if not link.grace_until or utc(link.grace_until) <= now() or row.generation != 1:
            raise held()
        current_inspection = await inspection(db, row)
        renewal_expiry = min(utc(link.grace_until), utc(current_inspection.expires_at))
        current = decision(row, current_inspection, rules)
        if current["decision"] != "confirm" or current["decision_reasons"] != ["caution"]:
            raise held()
        row, item = await prior_evidence(db, link, row, rules)
    else:
        if link.inspection_id != row.inspection_id or not link.confirmed_at:
            raise held()
        item = await inspection(db, row)
    if not row.result or any(
        row.result.get(k) != str(v)
        for k, v in {
            "skill_id": skill.id,
            "revision_id": link.revision_id,
            "installation_id": link.id,
            "decision_digest": link.decision_digest,
            "report_digest": item.report_digest,
        }.items()
    ):
        raise held()
    result = decision(row, item, rules, link.decision_digest)
    if (
        result["decision"] != "allow"
        or result["decision_digest"] != link.decision_digest
        or (publish and result["verdict"] == "do_not_install")
    ):
        raise held()
    rev = await db.scalar(
        select(SkillRevision)
        .filter_by(id=link.revision_id, skill_id=skill.id)
        .execution_options(populate_existing=True)
    )
    if (
        not rev
        or rev.content_hash != skill.content_hash
        or profile_hash(skill) != item.profile_digest
    ):
        raise held()
    try:
        entries = files(skill)
        if not matches_revision(rev, entries):
            raise held()
        actual = digest_package_files(entries)
    except PackageHashError as exc:
        if any(path == exc.path or path.startswith(exc.path + "/") for path in evaluation_inputs):
            raise invalid_material() from None
        raise held() from None
    except (OSError, ValueError):
        raise held() from None
    if actual != item.content_hash:
        raise held()
    expires = utc(item.expires_at)
    if renewal_expiry is not None:
        expires = min(expires, renewal_expiry)
    return Evidence(
        link.id,
        rev.id,
        item.id,
        row.source_ref.get("version"),
        item.fingerprint,
        item.profile_digest,
        item.report_digest,
        result["decision_digest"],
        actual,
        row.id,
        expires,
        link.hold_state,
    )


async def awaits_inspection(db: AsyncSession, ctx: OrgContext, skill: Skill) -> bool:
    """For a skill that ``verify`` holds: whether its version only waits to be inspected, after a
    change or because the last inspection is out of date. Nothing has refused it then."""
    from .without_review import require_not_refused

    rules = await policy.current(db, ctx.tenant_id)
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(**owner(skill), skill_id=skill.id, revision_id=skill.current_revision_id)
        .execution_options(populate_existing=True)
    )
    if rules.execution_stopped or not link:
        return False
    item = await db.get(SkillInspection, link.inspection_id) if link.inspection_id else None
    if item and utc(item.expires_at) > now() and item.fingerprint == scanner.fingerprint():
        return False
    try:
        await require_not_refused(db, skill, rules)
    except AppError:
        return False
    return True


async def read_verified_files(db, ctx, skill, *, publish=False):
    evidence = await verify(db, ctx, skill, publish=publish)
    if not evidence:
        return None
    try:
        entries = files(skill)
        if digest_package_files(entries) != evidence.execution_tree_hash:
            raise held()
        return dict(entries)
    except (OSError, ValueError, PackageHashError):
        raise held() from None


async def check_skill_access(
    db: AsyncSession,
    participant_id: UUID,
    action: str,
    pins: Pins,
    skill_id: UUID,
    expected: Evidence,
    execution_tree_hash: str,
) -> Decision:
    skill = await db.scalar(
        select(Skill)
        .filter_by(id=skill_id, tenant_id=pins.context.tenant_id, org_id=pins.context.org_id)
        .execution_options(populate_existing=True)
    )
    if not skill or skill.user_id != pins.context.user_id:
        return Decision("denied")
    try:
        actual = await verify(db, pins.context, skill, required=True, publish=action == "publish")
    except AppError:
        return Decision("held")
    if (
        not actual
        or actual != expected
        or actual.expires_at != expected.expires_at
        or actual.hold_state != expected.hold_state
    ):
        return Decision("stale")
    return await check_access(
        db,
        participant_id,
        action,
        replace(pins, files=(*pins.files, (actual.execution_tree_hash, execution_tree_hash))),
    )


async def guard_runtime(db, ctx, descriptors, mounted=None):
    from app.skills.package_hash import compute_package_tree_hash

    for raw in descriptors:
        try:
            key = UUID(str(raw["id"]))
        except (KeyError, TypeError, ValueError):
            raise held() from None
        found = await db.scalar(
            select(Skill).where(Skill.id == key).execution_options(populate_existing=True)
        )
        if not found:
            raise held()
        evidence = await verify(db, ctx, found)
        if evidence is None:
            if raw.get("inspection"):
                raise held()
            continue
        if (
            raw.get("inspection") != evidence.plan()
            or any(raw.get(k) != value for k, value in to_runtime_dict(found).items())
            or (raw.get("approval_default") or {}) != (found.approval_default or {})
            or (raw.get("execution_profile") or {}) != (found.execution_profile or {})
        ):
            raise held()
        if mounted is not None:
            descriptor = mounted.descriptors.get(found.slug)
            if not descriptor:
                raise held()
            try:
                actual = compute_package_tree_hash(descriptor.runtime_storage_path)
            except (OSError, ValueError, PackageHashError):
                raise held() from None
            if actual != evidence.execution_tree_hash:
                raise held()


async def legacy_write(db, ctx):
    rules = await policy.current(db, ctx.tenant_id)
    if rules.stopped or rules.mode == "enforce":
        raise AppError("intake_required", "검사를 마친 뒤 설치해 주세요.", 409)


async def usable(db, ctx, skill):
    try:
        await verify(db, ctx, skill)
    except AppError:
        return False
    return True
