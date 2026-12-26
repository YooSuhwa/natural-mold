from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.skill_sandbox import HOST_WORKSPACE_SKILLS
from app.authz.org_context import OrgContext
from app.authz.skill_binding_scope import private_skill_child_predicate
from app.exceptions import AppError
from app.marketplace.document_skills import DOCUMENT_STUDIOS
from app.marketplace.skill_runtime import SkillToolContext
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.models.skill_intake import SkillInspection, SkillIntake
from app.services.execution_contract.identity import digest
from app.services.skill_evaluation_file_adapter import normalize_evaluation_file_payload
from app.services.skill_evaluation_preparation_payload import MAX_EMBEDDED_EVALS_JSON_BYTES
from app.skills.package_hash import (
    PackageHashError,
    canonical_path,
    digest_package_files,
    register_path,
)
from app.storage.paths import resolve_company_data_path

from . import evidence
from .agent_workspace import Entries, TrialWorkspace, cleanup_workspace
from .evaluation import validate_cases
from .evidence import invalid_material as _invalid

__all__ = [
    "AgentMaterials",
    "TrialWorkspace",
    "cleanup_workspace",
    "inspect_materials",
    "prepare_materials",
]

FILTER_VERSION = "agent-materials-2"
_SCRIPT_TYPES = {".py", ".js", ".mjs", ".cjs"}
_NON_INPUT_TYPES = _SCRIPT_TYPES | {".sh", ".bat", ".cmd", ".ps1", ".exe", ".ts", ".pyw"}
_ORIGINS = {"text", "upload", "builder", "marketplace", "existing", "attachment", "github"}
_IMPORTED = ("builder", "package_import", "marketplace_import", "manual_prepare", "import")


@dataclass(frozen=True, slots=True)
class AgentMaterials:
    slug: str
    source_hash: str
    scripts: tuple[str, ...]
    _skill: Entries = field(repr=False)
    _inputs: tuple[tuple[int, Entries], ...] = field(repr=False)
    proof: evidence.Evidence | None = field(default=None, repr=False)

    def plan(self) -> dict:
        return {
            "filter_version": FILTER_VERSION,
            "source_hash": self.source_hash,
            "skill_hash": digest_package_files(self._skill),
            "input_hashes": {str(i): digest_package_files(files) for i, files in self._inputs},
        }

    def open_trial(
        self, *, run_id: UUID, trial_id: UUID, case_index: int, has_skill: bool
    ) -> TrialWorkspace:
        inputs = dict(self._inputs)
        if type(case_index) is not int or case_index not in inputs or type(has_skill) is not bool:
            raise _invalid()
        return TrialWorkspace.open(
            run_id=run_id,
            trial_id=trial_id,
            slug=self.slug,
            skill=self._skill if has_skill else (),
            inputs=inputs[case_index],
            scripts=self.scripts if has_skill else (),
        )


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _invalid()
    return obj


def _paths(case) -> list[str]:
    if not isinstance(case, dict):
        raise _invalid()
    metadata = case.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise _invalid()
    paths = case.get("files", metadata.get("files", []))
    if not isinstance(paths, list) or paths != metadata.get("files", paths):
        raise _invalid()
    seen: dict[str, str] = {}
    for path in paths:
        if not isinstance(path, str) or register_path(seen, path) != path:
            raise _invalid()
    return paths


def _case_key(case: object) -> str:
    if not isinstance(case, dict):
        raise _invalid()
    fields = {**(case.get("metadata") or {}), **case}
    identifier = fields.get("id", fields.get("external_id"))
    if type(identifier) is int or (isinstance(identifier, str) and identifier.strip()):
        return digest(["id", identifier])
    user_input = fields.get("input")
    if isinstance(user_input, str):
        user_input = user_input.strip()
    if not isinstance(user_input, (dict, str)) or not user_input:
        raise _invalid()
    return digest(["input", user_input])


def _remember_inputs(origins: dict[str, set[str]], cases: object) -> None:
    if not isinstance(cases, list):
        raise _invalid()
    for case in cases:
        paths = _paths(case)
        if paths:
            key = _case_key(case)
            for path in paths:
                origins.setdefault(path.casefold(), set()).add(key)


def _embedded_inputs(data: bytes, origins: dict[str, set[str]]) -> None:
    if len(data) > MAX_EMBEDDED_EVALS_JSON_BYTES:
        raise _invalid()
    raw = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    if isinstance(raw, list):
        raw = {"evals": raw}
    if not isinstance(raw, dict):
        raise _invalid()
    _remember_inputs(origins, normalize_evaluation_file_payload(raw)["evals"])


def _case_inputs(paths: Iterable[str], tree: dict[str, bytes]) -> Entries:
    inputs = []
    size = 0
    for name in sorted(paths):
        path = PurePosixPath(name.casefold())
        data = tree.get(name)
        if (
            data is None
            or path.name in {"skill.md", "evals.json"}
            or {"evals", "scripts"}.intersection(path.parts)
            or any(part.startswith(".") for part in path.parts)
            or path.suffix in _NON_INPUT_TYPES
            or len(data) > 16 * 1024
            or b"\x00" in data
            or data.startswith(b"#!")
        ):
            raise _invalid()
        size += len(data)
        if size > 64 * 1024:
            raise _invalid()
        data.decode("utf-8")
        inputs.append((name, data))
    return tuple(inputs)


def _eligibility(skill: Skill, report: dict) -> None:
    profile = skill.execution_profile or {}
    requirements = skill.credential_requirements or []
    if (
        skill.slug in DOCUMENT_STUDIOS
        or skill.slug in HOST_WORKSPACE_SKILLS
        or skill.slug in {"verified-document", "image-generation"}
        or profile.get("requires_workspace")
        or any(item.get("key") == "image_endpoint" for item in requirements)
    ):
        raise AppError("unsupported_skill", "이 스킬은 전용 실행 환경이 필요해요.", 409)
    if any(item.get("required") is not False for item in requirements):
        raise AppError(
            "credential_required", "외부 계정 연결이 필요한 스킬은 평가할 수 없어요.", 409
        )
    if (
        profile.get("requires_network")
        or profile.get("network_domains")
        or profile.get("tool_dependencies")
        or (skill.package_metadata or {}).get("tool_dependencies")
        or report.get("network")
    ):
        raise AppError("network_required", "외부 연결이 필요한 스킬은 평가할 수 없어요.", 409)


def _prepare(
    skill: Skill,
    proof: evidence.Evidence,
    source_ref: dict,
    excluded: set[str],
    selected: dict[int, tuple[str, list[str]]],
    origins: dict[str, set[str]],
    runtime_context: SkillToolContext | None,
) -> AgentMaterials:
    if "/" in skill.slug or canonical_path(skill.slug) != skill.slug or skill.slug.startswith("."):
        raise _invalid()
    entries = evidence.files(skill)
    source_hash = digest_package_files(entries)
    if not skill.storage_path or source_hash != proof.execution_tree_hash:
        raise evidence.held()
    if runtime_context is not None:
        mounted = runtime_context.descriptors.get(skill.slug)
        source = resolve_company_data_path(skill.storage_path, skill.tenant_id)
        if (
            not mounted
            or mounted.id != skill.id
            or mounted.slug != skill.slug
            or mounted.revision_id != proof.skill_revision_id
            or mounted.credential_bindings
            or mounted.original_storage_path != source
            or mounted.runtime_storage_path != source
            or runtime_context.user_id != skill.user_id
            or runtime_context.tenant_id != skill.tenant_id
        ):
            raise evidence.held()
    if (
        source_ref.get("count") != len(entries)
        or source_ref.get("size") != sum(len(body) for _, body in entries)
        or source_ref.get("slug") != skill.slug
    ):
        raise _invalid()
    tree = dict(entries)
    for name, body in entries:
        path = PurePosixPath(name.casefold())
        if path.name == "evals.json":
            _embedded_inputs(body, origins)
        if "evals" in path.parts or path.name == "evals.json":
            excluded.add(name)
    for key, paths in selected.values():
        for name in paths:
            owners = origins.get(name.casefold())
            if owners is not None and key not in owners:
                raise _invalid()
    inputs = tuple((i, _case_inputs(paths, tree)) for i, (_, paths) in sorted(selected.items()))
    hidden = {name.casefold() for name in excluded} | origins.keys()
    clean = tuple((name, body) for name, body in entries if name.casefold() not in hidden)
    if "SKILL.md" not in dict(clean):
        raise _invalid()
    scripts = tuple(
        name
        for name, _ in clean
        if name.startswith("scripts/")
        and PurePosixPath(name).suffix.lower() in _SCRIPT_TYPES
        and not any(part.startswith(".") for part in name.split("/"))
    )
    if not scripts:
        raise AppError("no_script", "실행할 스크립트가 없어요. 답변 평가를 이용해 주세요.", 409)
    return AgentMaterials(skill.slug, source_hash, scripts, clean, inputs, proof)


def _select_inputs(
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet | None,
    case_indexes: Sequence[int],
) -> tuple[set[str], dict[int, tuple[str, list[str]]]]:
    excluded: set[str] = set()
    selected: dict[int, tuple[str, list[str]]] = {}
    try:
        if cases is not None:
            if cases.skill_id != skill.id or cases.user_id != ctx.user_id:
                raise evidence.held()
            validate_cases(cases.evals, slug=skill.slug)
            if (
                not 1 <= len(case_indexes) <= 5
                or any(type(i) is not int or not 0 <= i < len(cases.evals) for i in case_indexes)
                or len(set(case_indexes)) != len(case_indexes)
            ):
                raise _invalid()
            for i, case in enumerate(cases.evals):
                paths = _paths(case)
                excluded.update(paths)
                if i in case_indexes:
                    selected[i] = (_case_key(case), paths)
    except (ValueError, TypeError, AttributeError, RecursionError, PackageHashError):
        raise _invalid() from None
    return excluded, selected


async def _load(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet | None,
    case_indexes: Sequence[int],
    runtime_context: SkillToolContext | None,
) -> AgentMaterials:
    if skill.is_system or evidence.owner(skill) != evidence.scope(ctx):
        raise evidence.held()
    excluded, selected = _select_inputs(ctx, skill, cases, case_indexes)
    inputs = frozenset(path for _, paths in selected.values() for path in paths)
    proof = await evidence.verify(db, ctx, skill, required=True, evaluation_inputs=inputs)
    if not proof:
        raise evidence.held()
    row = await db.scalar(
        select(SkillIntake)
        .filter_by(**evidence.scope(ctx), id=proof.intake_id, state="committed")
        .execution_options(populate_existing=True)
    )
    report = await db.scalar(
        select(SkillInspection.report).filter_by(
            **evidence.scope(ctx), id=proof.inspection_id, intake_id=proof.intake_id
        )
    )
    if (
        not row
        or not isinstance(report, dict)
        or digest(report) != proof.report_digest
        or not isinstance(row.source_ref, dict)
        or row.source not in _ORIGINS
        or row.source_ref.get("origin", row.source) not in _ORIGINS
    ):
        raise _invalid()
    if skill.kind == "text":
        raise AppError("no_script", "실행할 스크립트가 없어요. 답변 평가를 이용해 주세요.", 409)
    origins: dict[str, set[str]] = {}
    try:
        _eligibility(skill, report)
        history = await db.stream_scalars(
            select(SkillEvaluationSet.evals).where(
                SkillEvaluationSet.skill_id == skill.id,
                SkillEvaluationSet.source_kind.in_(_IMPORTED),
                private_skill_child_predicate(SkillEvaluationSet, ctx),
            )
        )
        try:
            async for items in history:
                _remember_inputs(origins, items)
        finally:
            await history.close()
        return await run_sync(
            _prepare, skill, proof, row.source_ref, excluded, selected, origins, runtime_context
        )
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, PackageHashError):
        raise _invalid() from None


async def inspect_materials(db: AsyncSession, ctx: OrgContext, skill: Skill) -> tuple[str, ...]:
    return (await _load(db, ctx, skill, None, (), None)).scripts


async def prepare_materials(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    cases: SkillEvaluationSet,
    *,
    case_indexes: Sequence[int],
    runtime_context: SkillToolContext | None = None,
) -> AgentMaterials:
    return await _load(db, ctx, skill, cases, case_indexes, runtime_context)
