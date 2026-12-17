"""Build a private candidate. Existing storage remains readable until the DB pointer commits."""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_sandbox import valid_domain
from app.config import settings
from app.error_codes import invalid_skill_package, marketplace_secret_detected
from app.marketplace.secret_scan import SECRET_CONTENT_PATTERNS, SECRET_FILE_PATTERNS
from app.models.skill import Skill
from app.skills.moldy_metadata import parse_moldy_metadata_content, validate_credential_requirements
from app.skills.package_hash import (
    PackageHashError,
    canonical_path,
    is_excluded_package_path,
    manifest,
)
from app.skills.packager import PackageInfo, extract_package
from app.storage.paths import resolve_company_data_path, tenant_relative


def check_bytes(name: str, data: bytes) -> None:
    if any(p.match(Path(name).name) for p in SECRET_FILE_PATTERNS) or any(
        p.search(data) or p.search(name.encode()) for p in SECRET_CONTENT_PATTERNS
    ):
        raise marketplace_secret_detected("파일 이름이나 내용에서 인증 정보를 발견했습니다.")


def check_text(text: str) -> bytes:
    data = text.encode()
    if len(data) > 5 * 1024**2:
        raise invalid_skill_package("5MB 이하의 본문을 입력해 주세요.")
    check_bytes("SKILL.md", data)
    return data


def declaration(root: Path) -> dict:
    path = root / "agents/moldy.yaml"
    if not path.exists():
        return {}
    try:
        metadata, errors = parse_moldy_metadata_content(path.read_text(encoding="utf-8"))
        profile = metadata.get("execution_profile", {})
        requirements = metadata.get("credential_requirements", [])
        domains = profile.get("network_domains", [])
        tools = metadata.get("tool_dependencies", [])
        if (
            errors
            or set(metadata)
            - {
                "execution_profile",
                "credential_requirements",
                "tool_dependencies",
                "schema_version",
                "version",
                "name",
                "description",
            }
            or set(profile)
            - {
                "requires_network",
                "network_domains",
                "requires_sandbox",
                "runtime",
                "entrypoint",
                "timeout_seconds",
                "requires_workspace",
            }
            or not isinstance(profile.get("requires_network", False), bool)
            or not isinstance(domains, list)
            or not all(isinstance(d, str) and valid_domain(d) for d in domains)
            or not isinstance(tools, list)
            or not all(isinstance(t, str) and t for t in tools)
            or not isinstance(requirements, list)
            or any(
                not isinstance(r, dict) or type(r.get("required")) is not bool for r in requirements
            )
            or validate_credential_requirements(requirements)
        ):
            raise ValueError
        return metadata
    except (UnicodeError, AttributeError, TypeError, ValueError):
        raise invalid_skill_package("agents/moldy.yaml의 실행 설정을 확인해 주세요.") from None


def validate(root: Path) -> dict:
    try:
        for count, (name, data) in enumerate(manifest(root, settings.skill_max_package_bytes), 1):
            if count > settings.skill_max_package_files:
                raise invalid_skill_package("파일 수를 줄여 주세요.")
            check_bytes(name, data)
        return declaration(root)
    except (OSError, PackageHashError):
        raise invalid_skill_package("패키지 파일과 용량을 확인해 주세요.") from None


@contextmanager
def staging(tenant_id: uuid.UUID | None) -> Iterator[Path]:
    root = resolve_company_data_path(
        tenant_relative(tenant_id, f"skill-intake/{uuid.uuid4()}/pkg"), tenant_id
    )
    root.mkdir(parents=True, mode=0o700)
    try:
        yield root
    finally:
        shutil.rmtree(root.parent, ignore_errors=True)


def promote(db: AsyncSession, root: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise invalid_skill_package("저장 위치가 이미 사용 중입니다.")
    root.rename(target)
    session = db.sync_session
    txn = session.get_nested_transaction() or session.get_transaction()

    def cleanup(_, previous):
        if previous is txn:
            shutil.rmtree(target, ignore_errors=True)

    event.listen(session, "after_soft_rollback", cleanup)


def sync_declaration(skill: Skill, metadata: dict) -> None:
    skill.credential_requirements = metadata.get("credential_requirements") or None
    skill.execution_profile = metadata.get("execution_profile") or None


def install_package(db: AsyncSession, skill: Skill, data: bytes, target: Path) -> PackageInfo:
    with staging(skill.tenant_id) as root:
        info = extract_package(data, root)
        sync_declaration(skill, validate(root))
        promote(db, root, target)
        return info


def replace_files(
    db: AsyncSession,
    skill: Skill,
    *,
    name: str = "SKILL.md",
    data: bytes | None = None,
    archive: bytes | None = None,
) -> None:
    if not skill.storage_path:
        raise ValueError("storage missing")
    old = resolve_company_data_path(skill.storage_path, skill.tenant_id)
    relative = tenant_relative(skill.tenant_id, f"skill-versions/{skill.id}/{uuid.uuid4()}")
    target = resolve_company_data_path(relative, skill.tenant_id)
    with staging(skill.tenant_id) as root:
        if archive is not None:
            extract_package(archive, root)
        else:
            if data is not None and len(data) > 5 * 1024**2:
                raise invalid_skill_package("파일 크기가 5MB를 넘습니다.")
            try:
                name = canonical_path(name)
                if is_excluded_package_path(name):
                    raise ValueError("excluded path")
                if skill.kind == "package":
                    for rel, body in manifest(old, settings.skill_max_package_bytes):
                        if rel == name or (data is None and rel.startswith(name + "/")):
                            continue
                        dest = root / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(body)
            except PackageHashError as exc:
                raise ValueError("invalid path") from exc
            if data is not None:
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as output:
                    output.write(data)
        if not (root / "SKILL.md").is_file():
            raise ValueError("SKILL.md is required")
        metadata = validate(root)
        if skill.kind == "package" and (
            archive is not None or name in {"agents/moldy.yaml", "agents"} or metadata
        ):
            sync_declaration(skill, metadata)
        promote(db, root, target)
        skill.storage_path = relative + ("/SKILL.md" if skill.kind == "text" else "")
