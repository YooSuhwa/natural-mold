"""Skill credential requirement handling + runtime env injection plan.

Spec §10.6 — the marketplace surfaces ``credential_requirements`` per
version. After install, the user must bind each requirement to a
concrete ``credentials`` row (or the install enters ``needs_setup``).

This module owns:

* ``CredentialRequirement`` — typed view over a single requirement entry
  in ``Skill.credential_requirements`` JSON.
* ``parse_requirements(skill)`` — JSON → list of dataclass instances.
* ``list_bindings(db, skill, user)`` — current user's binding rows.
* ``validate_binding(db, skill, user, requirement_key, credential_id)``
  — Spec §10.6 validation rules (ownership / definition_key / not-system).
* ``upsert_binding`` / ``delete_binding`` — mutate ``SkillCredentialBinding``.
* ``missing_required_keys(db, skill, user)`` — keys with required=True
  + no matching binding. Used by ``origin_service`` to flip the
  installation summary to ``needs_setup``.
* ``build_runtime_env(...)`` — *Slice E skeleton*. Returns the env-var
  plan (key → decrypted value) the executor will inject. Slice D leaves
  the body unimplemented except for the binding+env_map traversal — the
  Cipher V2 decrypt happens in Slice E.

Leaf-ish module: imports ``models`` + ``schemas`` only — no other
marketplace service modules.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate, private_scoped
from app.authz.skill_binding_scope import require_private_skill, skill_binding_scope_predicate
from app.credentials.boundary import open_values
from app.error_codes import (
    credential_not_found,
    marketplace_credential_mismatch,
    marketplace_credential_required,
)
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.skill import Skill


@dataclass(frozen=True)
class ResolvedCredentialEntry:
    """In-memory projection of a fully resolved + decrypted credential.

    Distinct from :class:`app.marketplace.skill_runtime.ResolvedCredential`
    so this leaf module doesn't depend on ``skill_runtime``. The
    runtime adapter wraps these into the descriptor shape.
    """

    credential_id: uuid.UUID
    definition_key: str
    env_map: dict[str, str]
    decrypted: dict[str, str]
    revision: str | None = None


@dataclass(frozen=True)
class CredentialRequirement:
    """Typed projection of a single ``credential_requirements[]`` JSON entry.

    Field names mirror ``CredentialRequirementOut`` so a caller can do
    ``CredentialRequirementOut(**asdict(req))`` cheaply.
    """

    key: str
    definition_key: str
    required: bool
    label: str
    description: str | None
    fields: tuple[str, ...]
    injection: str
    scope: str
    env_map: dict[str, str] | None

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CredentialRequirement:
        return cls(
            key=str(raw["key"]),
            definition_key=str(raw["definition_key"]),
            required=bool(raw.get("required", True)),
            label=str(raw.get("label", raw["key"])),
            description=raw.get("description"),
            fields=tuple(raw.get("fields") or []),
            injection=str(raw.get("injection", "env")),
            scope=str(raw.get("scope", "user")),
            env_map=raw.get("env_map") if isinstance(raw.get("env_map"), dict) else None,
        )


def parse_requirements(skill: Skill) -> list[CredentialRequirement]:
    """Convert ``Skill.credential_requirements`` JSON into typed objects.

    Returns an empty list when the column is NULL/empty/malformed — the
    runtime should never crash on a missing requirement list.
    """

    raw = skill.credential_requirements or []
    if not isinstance(raw, list):
        return []
    out: list[CredentialRequirement] = []
    for entry in raw:
        if not isinstance(entry, dict) or "key" not in entry or "definition_key" not in entry:
            continue
        try:
            out.append(CredentialRequirement.from_json(entry))
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def list_bindings(
    db: AsyncSession, *, skill: Skill, context: OrgContext
) -> list[SkillCredentialBinding]:
    """Bindings owned by ``user`` for the given skill (``scope='skill'``)."""

    await require_private_skill(db, skill, context)
    stmt = (
        select(SkillCredentialBinding)
        .join(Credential, Credential.id == SkillCredentialBinding.credential_id)
        .where(
            SkillCredentialBinding.skill_id == skill.id,
            skill_binding_scope_predicate(context),
            SkillCredentialBinding.scope == "skill",
            private_scope_predicate(Credential, context),
            Credential.is_system.is_(False),
        )
    )
    return list((await db.execute(stmt)).scalars().all())


async def validate_binding(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    requirement_key: str,
    credential_id: uuid.UUID,
) -> tuple[CredentialRequirement, Credential]:
    """Spec §10.6 — verify a proposed binding before persistence.

    Rules:

    1. Skill is owned by the user (``skill.user_id == user.id``). Mismatch
       raises ``skill_not_found`` so we don't leak existence of someone
       else's skill (enumeration oracle — rules/security.md).
    2. ``requirement_key`` exists on the skill's ``credential_requirements``.
       Unknown key → ``MARKETPLACE_CREDENTIAL_MISMATCH`` (400).
    3. Credential exists *and* is owned by the user. Both "missing" and
       "owned by someone else" collapse to ``credential_not_found``.
    4. Credential is NOT a system credential. System credentials are
       operator-managed and must never be hand-bound by users — rejecting
       them keeps the surface area small. ``marketplace_credential_mismatch``.
    5. ``credential.definition_key`` matches the requirement's expected
       definition. Mismatch → ``marketplace_credential_mismatch`` (400).
    """

    await require_private_skill(db, skill, context)

    requirements = {r.key: r for r in parse_requirements(skill)}
    requirement = requirements.get(requirement_key)
    if requirement is None:
        raise marketplace_credential_mismatch(f"unknown requirement_key '{requirement_key}'")

    credential = await db.scalar(
        private_scoped(
            select(Credential).where(
                Credential.id == credential_id,
                Credential.is_system.is_(False),
                Credential.status == "active",
            ),
            Credential,
            context,
        )
    )
    if credential is None:
        raise credential_not_found()

    if credential.definition_key != requirement.definition_key:
        raise marketplace_credential_mismatch(
            f"credential definition '{credential.definition_key}' "
            f"does not match requirement '{requirement.definition_key}'"
        )

    return requirement, credential


async def upsert_binding(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    requirement_key: str,
    credential_id: uuid.UUID,
) -> SkillCredentialBinding:
    """Validate + create/update a single binding. Caller commits."""

    await validate_binding(
        db,
        skill=skill,
        context=context,
        requirement_key=requirement_key,
        credential_id=credential_id,
    )

    stmt = select(SkillCredentialBinding).where(
        SkillCredentialBinding.skill_id == skill.id,
        skill_binding_scope_predicate(context),
        SkillCredentialBinding.requirement_key == requirement_key,
        SkillCredentialBinding.scope == "skill",
    )
    existing = (await db.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        existing.credential_id = credential_id
        return existing

    row = SkillCredentialBinding(
        skill_id=skill.id,
        user_id=context.user_id,
        requirement_key=requirement_key,
        credential_id=credential_id,
        scope="skill",
    )
    db.add(row)
    await db.flush()
    return row


async def delete_binding(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    requirement_key: str,
) -> bool:
    """Remove a binding. Returns True if a row was deleted."""

    await require_private_skill(db, skill, context)
    stmt = select(SkillCredentialBinding).where(
        SkillCredentialBinding.skill_id == skill.id,
        skill_binding_scope_predicate(context),
        SkillCredentialBinding.requirement_key == requirement_key,
        SkillCredentialBinding.scope == "skill",
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        return False
    await db.delete(row)
    return True


async def missing_required_keys(
    db: AsyncSession, *, skill: Skill, context: OrgContext
) -> list[str]:
    """Requirement keys with ``required=True`` and no user binding.

    ``scope='system_dependency'`` and ``scope='manual'`` keys never count
    as missing — the operator/user handles them out-of-band.
    """

    await require_private_skill(db, skill, context)
    requirements = parse_requirements(skill)
    user_required = [r for r in requirements if r.required and r.scope == "user"]
    if not user_required:
        return []
    bindings = await list_bindings(db, skill=skill, context=context)
    credentials = await db.scalars(
        private_scoped(
            select(Credential).where(
                Credential.id.in_([binding.credential_id for binding in bindings]),
                Credential.status == "active",
                Credential.is_system.is_(False),
            ),
            Credential,
            context,
        )
    )
    definitions = {credential.id: credential.definition_key for credential in credentials}
    bound_keys = {
        binding.requirement_key: definitions.get(binding.credential_id) for binding in bindings
    }
    return [r.key for r in user_required if bound_keys.get(r.key) != r.definition_key]


async def resolve_credential_bindings(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    agent_skill_config: dict[str, Any] | None = None,
    reraise: tuple[type[BaseException], ...] = (),
) -> tuple[dict[str, ResolvedCredentialEntry], list[str]]:
    """Slice E §8.2 — resolve each ``credential_requirements`` entry into
    a decrypted, env-mapped projection.

    Returns ``(resolved_by_key, missing_required_keys)``. A value that fails to open
    counts as missing, unless its error is one of ``reraise``.

    Override priority (Spec §8.4):

    1. ``agent_skill_config['credential_bindings'][requirement_key]``
       — per-agent override from ``agent_skills.config`` JSON.
    2. ``SkillCredentialBinding`` row (``scope='skill'``) for the user.
    3. Otherwise — counted as missing if the requirement is
       ``required=True`` and ``scope='user'``.

    Decryption uses ``credentials.boundary.open_values`` which
    is Cipher V2 + ``__external__`` ref expansion (same path as the
    rest of the codebase). The decrypted dict is held in memory only —
    callers are responsible for not logging the returned object.
    """

    await require_private_skill(db, skill, context)
    requirements = parse_requirements(skill)
    if not requirements:
        return {}, []

    bindings = await list_bindings(
        db,
        skill=skill,
        context=context,
    )
    candidates = await skill_credential_candidates(
        db,
        requirements=requirements,
        bindings=bindings,
        context=context,
        agent_skill_config=agent_skill_config,
    )
    return await open_skill_credentials(candidates, reraise=reraise)


async def skill_credential_candidates(
    db: AsyncSession,
    *,
    requirements: Sequence[CredentialRequirement],
    bindings: Sequence[SkillCredentialBinding],
    context: OrgContext,
    agent_skill_config: dict[str, Any] | None,
    metadata_only: bool = False,
    statuses: Collection[str] = ("active",),
) -> list[tuple[CredentialRequirement, Credential | None]]:
    """Select credentials for previously authorized requirements and binding rows."""
    ids = {row.requirement_key: row.credential_id for row in bindings}
    overrides = (agent_skill_config or {}).get("credential_bindings") or {}
    if isinstance(overrides, dict):
        for key, raw in overrides.items():
            try:
                ids[key] = uuid.UUID(str(raw))
            except (TypeError, ValueError):
                continue
    wanted = [req for req in requirements if req.injection == "env" and req.scope == "user"]
    if not wanted:
        return []
    query = private_scoped(
        select(Credential).where(
            Credential.id.in_({ids[req.key] for req in wanted if req.key in ids}),
            Credential.is_system.is_(False),
            Credential.status.in_(statuses),
        ),
        Credential,
        context,
    )
    if metadata_only:
        query = query.options(
            load_only(
                Credential.id, Credential.definition_key, Credential.updated_at, raiseload=True
            )
        )
    rows = {row.id: row for row in await db.scalars(query)}
    candidates: list[tuple[CredentialRequirement, Credential | None]] = []
    for req in wanted:
        credential = rows.get(ids[req.key]) if req.key in ids else None
        if credential is not None and credential.definition_key != req.definition_key:
            credential = None
        candidates.append((req, credential))
    return candidates


async def open_skill_credentials(
    candidates: Sequence[tuple[CredentialRequirement, Credential | None]],
    *,
    reraise: tuple[type[BaseException], ...] = (),
) -> tuple[dict[str, ResolvedCredentialEntry], list[str]]:
    """Open the selected values during hydration and report unsatisfied requirements
    (an error in ``reraise`` is raised instead)."""
    resolved: dict[str, ResolvedCredentialEntry] = {}
    missing: list[str] = []
    for req, credential in candidates:
        if credential is None:
            if req.required:
                missing.append(req.key)
            continue
        try:
            decrypted = await open_values(credential, "install")
        except reraise:
            raise
        except Exception:
            if req.required:
                missing.append(req.key)
            continue
        if not isinstance(decrypted, dict):
            if req.required:
                missing.append(req.key)
            continue
        resolved[req.key] = ResolvedCredentialEntry(
            credential_id=credential.id,
            revision=credential.connection_revision,
            definition_key=credential.definition_key,
            env_map=dict(req.env_map or {}),
            decrypted={k: str(v) for k, v in decrypted.items() if v is not None},
        )
    return resolved, missing


async def build_runtime_env(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    agent_skill_config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Plan the env vars to inject into the skill subprocess.

    Slice E §8.2 — full credential resolution + Cipher V2 decrypt.

    The function intentionally does *not* read os.environ — the
    executor injects this dict on top of a minimal base env (``PATH``,
    ``PYTHONPATH``, ``HOME``, ``SKILL_OUTPUT_DIR``, ``OUTPUTS_DIR``) so
    a stray host secret can't leak.

    Raises ``marketplace_credential_required`` when a required ``user``
    scope binding is missing — chat_service uses this for fail-fast on
    the way into the agent run.
    """

    resolved, missing = await resolve_credential_bindings(
        db,
        skill=skill,
        context=context,
        agent_skill_config=agent_skill_config,
    )
    if missing:
        raise marketplace_credential_required(
            f"missing required credential bindings: {', '.join(missing)}"
        )

    plan: dict[str, str] = {}
    for rc in resolved.values():
        for field, env_name in rc.env_map.items():
            value = rc.decrypted.get(field)
            if value is None:
                continue
            plan[env_name] = value
    return plan


async def run_keys(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    agent_skill_config: dict[str, Any] | None,
    statuses: Collection[str] = ("active",),
) -> list[tuple[CredentialRequirement, Literal["agent", "skill"] | None, Credential | None]]:
    """Each key the run reads, chosen as :func:`resolve_credential_bindings` chooses it
    (without opening it), with where it comes from."""
    await require_private_skill(db, skill, context)
    bindings = await list_bindings(db, skill=skill, context=context)
    candidates = await skill_credential_candidates(
        db,
        requirements=parse_requirements(skill),
        bindings=bindings,
        context=context,
        agent_skill_config=agent_skill_config,
        metadata_only=True,
        statuses=statuses,
    )
    overrides = (agent_skill_config or {}).get("credential_bindings") or {}
    pinned: set[str] = set()
    if isinstance(overrides, dict):
        for key, raw in overrides.items():
            try:
                uuid.UUID(str(raw))
            except (TypeError, ValueError):
                continue
            pinned.add(str(key))
    saved = {row.requirement_key for row in bindings}
    return [
        (req, "agent" if req.key in pinned else "skill" if req.key in saved else None, credential)
        for req, credential in candidates
    ]


__all__ = [
    "CredentialRequirement",
    "ResolvedCredentialEntry",
    "build_runtime_env",
    "delete_binding",
    "list_bindings",
    "missing_required_keys",
    "parse_requirements",
    "resolve_credential_bindings",
    "run_keys",
    "upsert_binding",
    "validate_binding",
]


_ITERABLE_HINT: Iterable[Any] = ()
