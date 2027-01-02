"""Read-only boundary to intake. Never infer inspection from a marketplace installation."""

import asyncio
import hashlib
import os
import re
import stat
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, utc
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.fence import RunFence
from app.config import settings
from app.exceptions import AppError
from app.marketplace.credential_requirements import run_keys
from app.models.marketplace import MarketplaceVersion
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillProfile
from app.services.execution_contract.identity import ContractError, digest
from app.skills.intake import evidence as intake
from app.skills.package_hash import digest_package_files, is_excluded_package_path


@dataclass(frozen=True, slots=True)
class SkillReader:
    """The person of a run that has no request of its own."""

    tenant: OrgContext


@dataclass(frozen=True, slots=True)
class Boundary:
    participant_id: UUID | None
    action: str
    pins: Pins
    tree_hash: str | None = None


@dataclass(frozen=True, slots=True)
class Inspection:
    installation_id: UUID
    skill_revision_id: UUID
    inspection_id: UUID
    source_version: str
    execution_tree_hash: str
    scanner_fingerprint: str
    profile_digest: str
    report_digest: str
    decision_digest: str
    hold_state: str
    expires_at: datetime
    connection_revisions: tuple[tuple[UUID, str], ...] = ()
    proof: intake.Evidence | None = None

    def validate(self, skill: Skill, *, instruction: bytes | None = None) -> None:
        installed = skill.content_hash
        if instruction is not None:
            if skill.kind != "text" or hashlib.sha256(instruction).hexdigest() != installed:
                raise ContractError("tree_changed")
            installed = digest_package_files([("SKILL.md", instruction)])
        if (
            self.hold_state != "allowed"
            or utc(self.expires_at) <= datetime.now(UTC)
            or self.skill_revision_id != skill.current_revision_id
            or not self.source_version
            or self.execution_tree_hash != installed
            or skill.is_dirty
            or not self.installation_id
            or not self.skill_revision_id
            or not self.inspection_id
            or any(
                not re.fullmatch("[0-9a-f]{64}", s)
                for s in (
                    self.execution_tree_hash,
                    self.scanner_fingerprint,
                    self.profile_digest,
                    self.report_digest,
                    self.decision_digest,
                )
            )
            or any(not revision for _, revision in self.connection_revisions)
        ):
            raise ContractError("inspection_held")

    def evidence(self) -> dict:
        return {
            **(
                {
                    "intake_id": str(self.proof.intake_id),
                    "hold_state": self.proof.hold_state,
                    "origin": self.proof.plan(),
                }
                if self.proof
                else {}
            ),
            "installation_id": str(self.installation_id),
            "source_version": self.source_version,
            "execution_tree_hash": self.execution_tree_hash,
            "connections": [[str(key), rev] for key, rev in self.connection_revisions],
            "skill_revision_id": str(self.skill_revision_id),
            "inspection_id": str(self.inspection_id),
            "scanner_fingerprint": self.scanner_fingerprint,
            "profile_digest": self.profile_digest,
            "report_digest": self.report_digest,
            "decision_digest": self.decision_digest,
            "expires_at": utc(self.expires_at).isoformat(),
        }


async def read_inspection(
    db: AsyncSession,
    fence: RunFence | SkillReader,
    agent_id: UUID,
    skill: Skill,
    boundary: Boundary | None = None,
) -> Inspection:
    ctx = fence.tenant
    if skill.user_id != ctx.user_id:
        raise ContractError("skill_not_attached")
    try:
        proof = await intake.verify(
            db, ctx, skill, required=True, publish=bool(boundary and boundary.action == "publish")
        )
        if proof is None or proof.hold_state not in {"active", "grace"}:
            raise ContractError("inspection_held")
        config = (
            await db.scalars(
                select(AgentSkillLink.config)
                .filter_by(agent_id=agent_id, skill_id=skill.id, link_status="active")
                .with_for_update()
            )
        ).one()
        keys = await run_keys(db, skill=skill, context=ctx, agent_skill_config=config)
        revisions = tuple(
            sorted((cred.id, cred.connection_revision) for _, _, cred in keys if cred is not None)
        )
        if boundary and boundary.participant_id:
            pins = replace(boundary.pins, credentials=(*boundary.pins.credentials, *revisions))
            decision = await intake.check_skill_access(
                db,
                boundary.participant_id,
                boundary.action,
                pins,
                skill.id,
                proof,
                boundary.tree_hash if boundary.tree_hash is not None else proof.execution_tree_hash,
            )
            if not decision.allowed:
                raise ContractError("access_revoked")
    except AppError as error:
        raise ContractError("inspection_held") from error
    return Inspection(
        proof.installation_id,
        proof.skill_revision_id,
        proof.inspection_id,
        proof.version_pin,
        proof.execution_tree_hash,
        proof.scanner_fingerprint,
        proof.profile_digest,
        proof.report_digest,
        proof.decision_digest,
        "allowed",
        proof.expires_at,
        revisions,
        proof,
    )


async def inspect_link(
    db: AsyncSession,
    fence: RunFence | SkillReader,
    agent_id: UUID,
    skill_id: UUID,
    boundary: Boundary | None = None,
    *,
    instruction_only: bool = False,
) -> tuple[Skill, Inspection]:
    skill = await db.scalar(
        select(Skill)
        .join(AgentSkillLink, AgentSkillLink.skill_id == Skill.id)
        .where(
            AgentSkillLink.agent_id == agent_id,
            AgentSkillLink.link_status == "active",
            Skill.id == skill_id,
            private_scope_predicate(Skill, fence.tenant),
            Skill.kind == ("text" if instruction_only else "package"),
        )
        .with_for_update(of=[Skill, AgentSkillLink])
        .execution_options(populate_existing=True)
    )
    if not skill:
        raise ContractError("skill_not_attached")
    if instruction_only:
        from app.authz.moldy_links import attached

        link = await db.scalar(
            select(AgentSkillLink).filter_by(agent_id=agent_id, skill_id=skill.id)
        )
        if (
            not boundary
            or boundary.action not in {"read", "model"}
            or skill.execution_profile
            or not link
            or not await attached(db, fence.tenant, link, "skill")
        ):
            raise ContractError("skill_not_attached")
    verdict = await read_inspection(db, fence, agent_id, skill, boundary)
    if not verdict:
        raise ContractError("inspection_missing")
    instruction = None
    if instruction_only:
        from app.storage.paths import run_data_path_or_none

        path = (
            run_data_path_or_none(skill.storage_path, fence.tenant.tenant_id)
            if skill.storage_path
            else None
        )
        if not path:
            raise ContractError("skill_not_attached")
        files = await asyncio.to_thread(
            verified_files, path, verdict.execution_tree_hash, instruction_only=True
        )
        instruction = files["SKILL.md"]
    verdict.validate(skill, instruction=instruction)
    return skill, verdict


def manifest(root: Path) -> dict[str, bytes]:
    """Only regular files opened below the same directory handle can reach a mount."""
    files: dict[str, bytes] = {}
    keys: set[str] = set()
    remaining = settings.skill_max_package_bytes

    def visit(fd: int, prefix: str) -> None:
        nonlocal remaining
        for raw in os.listdir(fd):
            name = unicodedata.normalize("NFC", raw)
            rel = prefix + name
            if is_excluded_package_path(rel):
                continue
            if (
                rel.casefold() in keys
                or "\\" in name
                or not name.isprintable()
                or len(keys) >= 10000
                or rel.count("/") > 40
            ):
                raise ContractError("unsafe_path")
            keys.add(rel.casefold())
            entry = os.stat(raw, dir_fd=fd, follow_symlinks=False)
            if not (stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode)):
                raise ContractError("unsafe_path")
            child = os.open(raw, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
            try:
                meta = os.fstat(child)
                if not os.path.samestat(meta, entry):
                    raise ContractError("tree_changed")
                if stat.S_ISDIR(meta.st_mode):
                    visit(child, rel + "/")
                elif stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1:
                    with os.fdopen(child, "rb", closefd=False) as stream:
                        data = stream.read(remaining + 1)
                    remaining -= len(data)
                    if remaining < 0:
                        raise ContractError("oversize")
                    files[rel] = data
                else:
                    raise ContractError("unsafe_path")
            finally:
                os.close(child)

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        visit(fd, "")
    finally:
        os.close(fd)
    return files


def verified_files(
    root: Path, expected: str, *, instruction_only: bool = False
) -> dict[str, bytes]:
    if instruction_only:
        with os.fdopen(os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            limit = min(5 * 1024**2, settings.skill_max_package_bytes)
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > limit:
                raise ContractError("unsafe_path")
            body = stream.read(limit + 1)
            if len(body) != meta.st_size:
                raise ContractError("tree_changed")
            files = {"SKILL.md": body}
    else:
        files = manifest(root)
    if not files or digest_package_files(sorted(files.items())) != expected:
        raise ContractError("tree_changed")
    return files


async def registered(db: AsyncSession, skill: Skill, inspection: Inspection) -> SkillProfile | None:
    if not skill.source_marketplace_item_id or not skill.source_marketplace_version_id:
        return None
    inspection.validate(skill)
    profile = await db.scalar(
        select(SkillProfile)
        .filter_by(
            source_item_id=skill.source_marketplace_item_id,
            source_version_id=skill.source_marketplace_version_id,
            installed_sha256=inspection.execution_tree_hash,
            hash_version=1,
        )
        .execution_options(populate_existing=True)
    )
    if not profile:
        if await db.scalar(
            select(SkillProfile.profile_id).filter_by(
                source_version_id=skill.source_marketplace_version_id, hash_version=1
            )
        ):
            raise ContractError("profile_changed")
        return None
    source = await db.get(MarketplaceVersion, profile.source_version_id, populate_existing=True)
    if (
        not source
        or source.item_id != profile.source_item_id
        or source.resource_type != "skill"
        or source.payload_kind != "skill_package"
        or source.content_hash != profile.distribution_sha256
        or not profile.spec
        or intake.profile_hash(skill) != inspection.profile_digest
        or profile.state != "active"
    ):
        raise ContractError("profile_changed")
    return profile


async def _boundary(
    db: AsyncSession, fence: RunFence | SkillReader, agent_id: UUID | None, action: str
) -> Boundary:
    from app.skills.execution.execution_plans import authorize

    if isinstance(fence, SkillReader):
        return Boundary(None, action, Pins(fence.tenant))
    actor, _, epoch = await authorize(db, fence, action)
    if actor.actor_agent_id != agent_id:
        raise ContractError("skill_not_attached")
    return Boundary(
        actor.participant_id, action, Pins(fence.tenant, fence.credentials, policy_epoch=epoch)
    )


async def checked_mounts(cfg, fence: RunFence | SkillReader, db: AsyncSession) -> list[dict]:
    from app.services.artifacts import document_engine
    from app.skills.runtime_dict import to_runtime_dict
    from app.storage.paths import run_data_path_or_none

    boundary = await _boundary(db, fence, UUID(str(cfg.agent_id)), "read")
    allowed = []
    for entry in cfg.agent_skills:
        try:
            skill, inspection = await inspect_link(
                db,
                fence,
                UUID(str(cfg.agent_id)),
                UUID(str(entry["id"])),
                boundary,
                instruction_only=entry.get("kind") == "text",
            )
            if (
                not skill.storage_path
                or skill.slug != entry.get("slug")
                or not re.fullmatch(r"[\w-]+", skill.slug)
            ):
                continue
            path = run_data_path_or_none(skill.storage_path, fence.tenant.tenant_id)
            if not path:
                continue
            await asyncio.to_thread(
                verified_files,
                path,
                inspection.execution_tree_hash,
                instruction_only=skill.kind == "text",
            )
            profile = await registered(db, skill, inspection)
            spec = profile.spec if profile else {}
            adapter = spec.get("adapter")
            if adapter in ("studio", "diagram") and (
                spec.get("adapter_version") != 1
                or spec.get("image_digest") != document_engine.image(adapter)
                or not await document_engine.available(adapter)
            ):
                adapter = None
            allowed.append(
                {
                    **entry,
                    **to_runtime_dict(skill),
                    **({"inspection": inspection.proof.plan()} if inspection.proof else {}),
                    **(
                        {"_instruction_tree": inspection.execution_tree_hash}
                        if skill.kind == "text"
                        else {}
                    ),
                    "_inspection": digest(inspection.evidence()),
                    "_execution_adapter": adapter,
                }
            )
        except (ContractError, ValueError, OSError, KeyError):
            continue
    return allowed


async def check_mounted_access(db, cfg, fence, mounted):
    reader = await _boundary(db, fence, mounted.agent_id, "model")
    for raw in cfg.agent_skills:
        desc = mounted.descriptors[raw["slug"]]
        files = await asyncio.to_thread(
            verified_files, desc.runtime_storage_path, desc.installed_sha256
        )
        boundary = replace(reader, tree_hash=digest_package_files(sorted(files.items())))
        skill, current = await inspect_link(
            db,
            fence,
            mounted.agent_id,
            desc.id,
            boundary,
            instruction_only=raw.get("kind") == "text",
        )
        if digest(current.evidence()) != desc.inspection_digest:
            raise ContractError("inspection_changed")
        await registered(db, skill, current)


async def register_profile(
    db: AsyncSession, version_id: UUID, assembled: Path, distribution_sha256: str, spec: dict
) -> SkillProfile:
    """Platform deployment only. The spec comes from the release manifest, never the package."""
    version = await db.get_one(
        MarketplaceVersion, version_id, with_for_update=True, populate_existing=True
    )
    if (
        version.resource_type != "skill"
        or version.payload_kind != "skill_package"
        or not re.fullmatch("[0-9a-f]{64}", distribution_sha256)
        or distribution_sha256 != version.content_hash
        or spec.get("adapter") not in {"isolated_script", "image", "diagram", "studio"}
        or spec.get("adapter_version") != 1
        or not re.fullmatch("sha256:[0-9a-f]{64}", spec.get("image_digest", ""))
        or spec.get("hosts")
        or spec.get("credential_bindings")
    ):
        raise ContractError("invalid_release")
    files = await asyncio.to_thread(manifest, assembled)
    if not files:
        raise ContractError("empty_package")
    installed = digest_package_files(sorted(files.items()))
    row = await db.scalar(
        select(SkillProfile)
        .filter_by(source_version_id=version_id, hash_version=1)
        .with_for_update()
    )
    if row:
        if (
            row.state != "active"
            or row.spec != spec
            or row.installed_sha256 != installed
            or row.distribution_sha256 != distribution_sha256
            or row.source_item_id != version.item_id
        ):
            raise ContractError("profile_changed")
        return row
    row = SkillProfile(
        source_item_id=version.item_id,
        source_version_id=version_id,
        installed_sha256=installed,
        distribution_sha256=distribution_sha256,
        spec=spec,
        hash_version=1,
        state="active",
    )
    db.add(row)
    await db.flush()
    return row


async def review_installed(
    db: AsyncSession, fence: RunFence, agent_id: UUID, *, after: UUID | None = None, limit: int = 50
) -> list[tuple[UUID, str]]:
    """Page through existing links without changing any install, verdict or grant."""
    from app.storage.paths import run_data_path_or_none

    if not 1 <= limit <= 100:
        raise ValueError("invalid batch size")
    query = (
        select(Skill.id)
        .join(AgentSkillLink, AgentSkillLink.skill_id == Skill.id)
        .where(
            private_scope_predicate(Skill, fence.tenant),
            AgentSkillLink.agent_id == agent_id,
            Skill.kind == "package",
        )
    )
    if after:
        query = query.where(Skill.id > after)
    result = []
    for skill_id in await db.scalars(query.order_by(Skill.id).limit(limit)):
        try:
            skill, proof = await inspect_link(db, fence, agent_id, skill_id)
            path = (
                run_data_path_or_none(skill.storage_path, fence.tenant.tenant_id)
                if skill.storage_path
                else None
            )
            if not path:
                raise ContractError("path_missing")
            await asyncio.to_thread(verified_files, path, proof.execution_tree_hash)
            status = "verified" if await registered(db, skill, proof) else "unregistered"
        except ContractError as exc:
            status = exc.code
        except (ValueError, OSError):
            status = "unreadable"
        result.append((skill_id, status))
    return result
