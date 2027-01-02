"""Skill runtime context — per-thread mount + credential injection plan.

Spec §8.2 + §9. ADR-017 Slice E surface that the executor consumes.

The four-level data shape (defined here, populated by ``build_skill_runtime_context``):

* ``ResolvedCredential``    — one decrypted secret + its env mapping.
* ``SkillRuntimeDescriptor``— a single attached skill: where it came from
                              on disk, where it lives in the per-thread
                              runtime root, and the resolved bindings.
* ``SkillToolContext``      — the bundle threaded into
                              ``_create_skill_execute_tool``. Encapsulates
                              ``thread_id``, ``output_dir``, ``runtime_root``,
                              and the slug → descriptor map.

Stage 1 (this file):
    * Dataclasses defined.
    * ``build_skill_runtime_context(cfg, db=None)`` populates the bundle
      with the *legacy* defaults so behaviour is bit-for-bit identical
      to the pre-Slice-E executor — that means ``runtime_root`` points
      at the global ``_DATA_DIR`` and ``descriptors`` is keyed by
      whatever slug the skill carries. The per-thread copytree + slug
      enforcement land in stage 2.

Stage 2 will:
    * Switch ``runtime_root`` to ``_DATA_DIR / "runtime" / thread_id / "skills"``.
    * ``shutil.copytree`` each attached skill into ``runtime_root / slug``.
    * Populate ``descriptor.runtime_storage_path``.
    * Empty descriptors → no skill is reachable (selected-skill mount).

Stage 3 will:
    * Resolve each requirement key → credential row → decrypted dict
      via ``credential_requirements`` + Cipher V2.
    * Fill ``descriptor.credential_bindings`` so the execute tool can
      compose the per-script env on the hot path without a DB round-trip.
"""

from __future__ import annotations

import logging
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from app.agent_runtime.runtime_config import _DATA_DIR
from app.marketplace.document_skills import DOCUMENT_STUDIOS
from app.storage.paths import run_data_path_or_none
from app.tools.keys import ASKS_FIRST

logger = logging.getLogger(__name__)
type SkillExecutionAuditKind = Literal[
    "execute_in_skill",
    "skill_evaluation",
    "skill_evaluation.agent",
    "skill_builder.draft_test",
]

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent_runtime.runtime_config import AgentConfig


@dataclass(frozen=True)
class ResolvedCredential:
    """A decrypted credential ready for env-var injection.

    ``decrypted`` is in-memory only — never serialized, never logged. The
    redaction helper (Slice E §13.2) consumes the *mapped* env var names
    so that stdout/stderr replays don't leak values.
    """

    credential_id: uuid.UUID
    definition_key: str
    env_map: dict[str, str]
    decrypted: dict[str, str]


@dataclass
class SkillRuntimeDescriptor:
    """Per-skill view used by the execute tool to validate + inject env.

    * ``id`` / ``slug`` come from the DB row.
    * ``original_storage_path`` is the canonical user-owned location.
    * ``runtime_storage_path`` is where the executor mounts a *copy*
      for this thread. Stage 1 holds the same value as
      ``original_storage_path`` (no per-thread copy yet); stage 2
      switches to ``runtime_root / slug``.
    * ``credential_bindings`` maps a requirement key to the resolved
      credential — only populated in stage 3.
    """

    id: uuid.UUID
    slug: str
    name: str
    description: str
    original_storage_path: Path
    runtime_storage_path: Path
    execution_profile: dict[str, Any] | None = None
    credential_bindings: dict[str, ResolvedCredential] = field(default_factory=dict)
    approval_default: dict[str, Any] | None = None
    asks_first: bool = False
    source_item_id: uuid.UUID | None = None
    source_version_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    installed_sha256: str | None = None
    inspection_digest: str | None = None
    inspection: dict[str, Any] | None = None


@dataclass
class SkillToolContext:
    """Container the executor passes to ``_create_skill_execute_tool``.

    Carries every piece of state the per-script subprocess needs:

    * ``thread_id``    — used to scope output URLs (``/api/conversations/<id>/files/``)
                         and the runtime root.
    * ``output_dir``   — concrete path where script outputs land.
                         Stays mounted at ``data/conversations/<thread_id>``.
    * ``runtime_root`` — the directory the LLM is allowed to ``cd`` into.
                         Stage 1: ``_DATA_DIR`` (legacy). Stage 2: per-thread.
    * ``descriptors``  — slug → ``SkillRuntimeDescriptor``. Stage 2 uses
                         this map to enforce "selected skills only" —
                         an unknown slug returns the documented error.
                         Stage 1 leaves the map empty so existing tests
                         that hit the broad-mount surface keep passing.
    """

    thread_id: str
    output_dir: Path
    runtime_root: Path
    descriptors: dict[str, SkillRuntimeDescriptor] = field(default_factory=dict)
    user_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None
    run_id: str | None = None
    audit_kind: SkillExecutionAuditKind = "execute_in_skill"
    goal_sandbox_run_id: str | None = field(default=None, kw_only=True)
    document_publisher: Callable[[Path, str, str], Awaitable[str]] | None = field(
        default=None, kw_only=True
    )
    studio_publishers: dict[str, Callable[[Path, str, str], Awaitable[str]]] = field(
        default_factory=dict, kw_only=True
    )
    document_script: Path | None = field(default=None, kw_only=True)
    recheck: Callable[[], Awaitable[None]] | None = field(default=None, kw_only=True)
    evaluation_observer: Callable[[dict[str, Any]], None] | None = field(default=None, kw_only=True)
    requires_sandbox: bool = field(default=False, kw_only=True)
    tenant_id: uuid.UUID = field(kw_only=True)


def _per_thread_runtime_root(
    data_dir: Path,
    thread_id: str,
    *,
    agent_runtime_name: str | None = None,
) -> Path:
    """Slice E stage 2 — per-thread mount root.

    Layout::

        data/
        ├── runtime/
        │   └── <thread_id>/
        │       └── skills/
        │           ├── <slug-A>/
        │           │   └── SKILL.md
        │           └── <slug-B>/
        │               └── SKILL.md
        ├── skills/                # user-owned canonical storage
        └── conversations/<thread_id>/   # script outputs

    LangGraph ``thread_id`` is reused so the cleanup job can correlate
    runtime roots with active checkpoints (Spec §9 and
    docs/archive/agent-sessions/progress.txt).
    """

    if agent_runtime_name:
        return (
            data_dir / "runtime" / thread_id / "agents" / agent_runtime_name / "skills"
        ).resolve()
    return (data_dir / "runtime" / thread_id / "skills").resolve()


def skill_directories(ctx: SkillToolContext, slug: str) -> set[str]:
    """What the agent of ``ctx`` may call its skill: the path it is told of, or the short one."""
    short = f"/runtime/{ctx.thread_id}/skills/{slug}"
    owner = ctx.runtime_root.parent
    if owner.parent.name != "agents":
        return {short}
    return {short, f"/runtime/{ctx.thread_id}/agents/{owner.name}/skills/{slug}"}


def _uuid_or_none(raw: str | None) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


def _materialize_skill(descriptor: SkillRuntimeDescriptor, runtime_root: Path) -> None:
    """Copy a single skill's bytes into ``runtime_root/<slug>``.

    Sync helper (caller wraps with ``asyncio.to_thread`` if needed).

    * package-kind skills: ``copytree`` the original dir.
    * text-kind skills: the original ``storage_path`` is a single
      ``SKILL.md`` file — recreate the wrapping dir + copy the file.
    * Existing target dir is wiped first so re-runs are idempotent.
    * ``symlinks=False`` (Spec §9 — writes must NOT flow back to the
      shared canonical storage).
    """

    target = runtime_root / descriptor.slug
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    src = descriptor.original_storage_path
    if not src.exists():
        logger.warning(
            "skill_runtime materialize skipped — source missing: skill=%s path=%s",
            descriptor.slug,
            src,
        )
        return
    if src.is_file():
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target / "SKILL.md")
    else:
        from app.skills.package_hash import manifest

        for rel, body in manifest(src):
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)


def _build_descriptor_from_skill_dict(
    raw: dict[str, Any], runtime_root: Path, tenant_id: uuid.UUID | None = None
) -> SkillRuntimeDescriptor | None:
    """Translate a single ``agent_skills`` entry (see
    ``app.skills.service.to_runtime_dict``) into a runtime descriptor.

    Returns ``None`` when the entry is malformed — caller filters.
    """

    skill_id_raw = raw.get("id")
    slug = raw.get("slug") or ""
    storage_path = raw.get("storage_path") or ""
    if not skill_id_raw or not slug:
        return None
    try:
        skill_id = uuid.UUID(str(skill_id_raw))
    except (TypeError, ValueError):
        return None
    original = run_data_path_or_none(storage_path, tenant_id) if storage_path else runtime_root
    if original is None:
        return None
    return SkillRuntimeDescriptor(
        id=skill_id,
        slug=str(slug),
        name=str(raw.get("name") or slug),
        description=str(raw.get("description") or ""),
        source_item_id=_uuid_or_none(raw.get("source_item_id")),
        source_version_id=_uuid_or_none(raw.get("source_version_id")),
        revision_id=_uuid_or_none(raw.get("revision_id")),
        installed_sha256=raw.get("_instruction_tree")
        if raw.get("kind") == "text" and raw.get("_inspection")
        else raw.get("installed_sha256"),
        inspection_digest=raw.get("_inspection"),
        original_storage_path=original,
        inspection=raw.get("inspection"),
        runtime_storage_path=original,
        execution_profile=(
            raw.get("execution_profile") if isinstance(raw.get("execution_profile"), dict) else None
        ),
        approval_default=(
            raw.get("approval_default") if isinstance(raw.get("approval_default"), dict) else None
        ),
        asks_first=bool(raw.get(ASKS_FIRST)),
    )


def build_skill_runtime_context(
    cfg: AgentConfig,
    *,
    data_dir: Path,
    output_root: Path | None = None,
) -> SkillToolContext:
    """Synchronous part of the context build — per-thread mount only.

    Credential resolution lives in a separate async step
    (:func:`resolve_runtime_credentials`) so tests + non-DB callsites
    can exercise the mount path without spinning a session.

    Stage 2 — per-thread runtime root with ``copytree(symlinks=False)``
    of each attached skill. ``descriptors`` is keyed by slug;
    ``execute_in_skill`` rejects unknown slugs (selected-skill mount).
    """

    conversation_output_root = (
        output_root if output_root is not None else data_dir / "conversations"
    )
    output_dir = (conversation_output_root / cfg.thread_id).resolve()
    runtime_root = _per_thread_runtime_root(
        data_dir,
        cfg.thread_id,
        agent_runtime_name=getattr(cfg, "agent_runtime_name", None),
    )

    descriptors: dict[str, SkillRuntimeDescriptor] = {}
    if cfg.agent_skills:
        runtime_root.mkdir(parents=True, exist_ok=True)

        for raw in cfg.agent_skills:
            descriptor = _build_descriptor_from_skill_dict(
                raw, runtime_root, cfg.org_context.tenant_id
            )
            if descriptor is None:
                continue
            descriptor.runtime_storage_path = runtime_root / descriptor.slug
            if descriptor.inspection_digest:
                target = descriptor.runtime_storage_path
                if target.exists():
                    shutil.rmtree(target)
                target.mkdir()
                from app.marketplace.skill_execution_profiles import verified_files

                files = verified_files(
                    descriptor.original_storage_path,
                    descriptor.installed_sha256 or "",
                    instruction_only=raw.get("kind") == "text",
                )
                for name, data in files.items():
                    path = target / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(data)
            else:
                _materialize_skill(descriptor, runtime_root)
            descriptors[descriptor.slug] = descriptor

    from functools import partial

    publisher = None
    script = None
    studio_publishers = {}
    studios = DOCUMENT_STUDIOS.keys() & descriptors.keys()
    if studios:
        from app.services import verified_skill
        from app.services.document_studio import publish

        cid = _uuid_or_none(cfg.thread_id)
        actor = _uuid_or_none(cfg.credential_subject_user_id or cfg.user_id)
        if cid and actor == cfg.org_context.user_id and cfg.room_execution is None:
            for slug in studios:
                if publish.enabled(slug):
                    studio_publishers[slug] = partial(publish.publish, cfg.org_context, cid, slug)
                    script = verified_skill.SCRIPT
    if "verified-document" in descriptors:
        from app.services import verified_skill

        if verified_skill.supported():
            publisher = verified_skill.publish
            script = verified_skill.SCRIPT

    return SkillToolContext(
        document_publisher=publisher,
        studio_publishers=studio_publishers,
        document_script=script,
        thread_id=cfg.thread_id,
        output_dir=output_dir,
        runtime_root=runtime_root,
        descriptors=descriptors,
        user_id=_uuid_or_none(cfg.credential_subject_user_id or cfg.user_id),
        agent_id=_uuid_or_none(cfg.agent_id),
        tenant_id=cfg.org_context.tenant_id,
        requires_sandbox=cfg.room_execution is not None,
    )


async def resolve_runtime_credentials(
    ctx: SkillToolContext,
    *,
    db: AsyncSession,
    cfg: AgentConfig,
) -> None:
    """Stage 3 — populate ``descriptor.credential_bindings`` for each
    attached skill. Mutates ``ctx`` in place.

    Raises ``marketplace_credential_required`` when a required ``user``
    binding is missing for any attached skill (Spec §8.3 — fail-fast at
    agent build before any LLM token is spent). Skips when ``cfg.user_id``
    is empty (DB-free unit tests, trigger mode). With the runtime connection flags
    the error carries one ``missing`` requirement per skill (``resource.type`` skill,
    ``connect.kind`` api_key; 3-6) outside rooms, so the failed start shows the key card
    and can wait for the binding. A send that collects what it waits for (2-2; it builds
    its subagents before it is accepted) adds them to its requirements instead and leaves
    those skills without keys: the send then waits, so nothing runs with them. Database
    trouble while a skill's keys are read is ``CREDENTIAL_TEMPORARILY_UNAVAILABLE`` (503)
    with a ``transient`` requirement there, as for an MCP server (1-3), not a missing key:
    nothing waits for it.
    """

    from dataclasses import replace

    from app.agent_runtime.room_skill_connections import (
        RoomSkillConnection,
        resolve_room_skill_credentials,
    )
    from app.credentials import connection_requirements as requirements
    from app.credentials.run_resolution import collect_waitable
    from app.database_errors import CONNECTION_ERRORS
    from app.error_codes import marketplace_credential_required, skill_not_found
    from app.exceptions import AppError
    from app.marketplace.credential_requirements import resolve_credential_bindings
    from app.models.skill import Skill as _Skill

    room = cfg.room_execution is not None
    if room:
        cfg.room_skill_connections = ()
    if not cfg.agent_skills or not (cfg.credential_subject_user_id or cfg.user_id):
        return
    try:
        user_uuid = uuid.UUID(str(cfg.credential_subject_user_id or cfg.user_id))
    except (TypeError, ValueError):
        if room:
            raise skill_not_found() from None
        return

    plan = cfg.access_plan
    if room and (
        plan is None
        or plan.subject.context != cfg.org_context
        or plan.subject.account_user_id != user_uuid
        or str(plan.agent.id) != cfg.agent_id
    ):
        raise skill_not_found()
    pins: list[RoomSkillConnection] = []
    raw_by_slug: dict[str, dict[str, Any]] = {
        str(r.get("slug") or ""): r for r in cfg.agent_skills if isinstance(r, dict)
    }

    aggregated_missing: list[str] = []
    needed: list[dict[str, Any]] = []
    for slug, descriptor in ctx.descriptors.items():
        raw = raw_by_slug.get(slug) or {}
        try:
            skill_uuid = descriptor.id
        except AttributeError:
            continue

        if room and plan is not None:
            resolved, missing = await resolve_room_skill_credentials(db, plan, skill_uuid)
            pins.extend(
                RoomSkillConnection(skill_uuid, key, entry.credential_id, entry.revision)
                for key, entry in resolved.items()
            )
        else:
            skill = await db.get(_Skill, skill_uuid)
            if skill is None:
                continue
            agent_config_override = (
                raw.get("config") if isinstance(raw.get("config"), dict) else None
            )
            try:
                resolved, missing = await resolve_credential_bindings(
                    db,
                    skill=skill,
                    context=replace(cfg.org_context, user_id=user_uuid),
                    agent_skill_config=agent_config_override,
                    reraise=CONNECTION_ERRORS if requirements.runtime_enabled() else (),
                )
            except CONNECTION_ERRORS as lost:
                if not requirements.runtime_enabled():
                    raise
                name = str(getattr(descriptor, "name", "") or slug)
                unavailable = AppError(
                    "CREDENTIAL_TEMPORARILY_UNAVAILABLE", f"{name}에 잠시 연결할 수 없어요.", 503
                )
                transient = requirements.requirement(
                    reason="transient",
                    resource_type="skill",
                    resource_id=skill_uuid,
                    resource_name=name,
                    subject_user_id=user_uuid,
                    requester_user_id=cfg.org_context.user_id,
                    connect_kind="none",
                    phase="launch",
                )
                raise requirements.attach(unavailable, [transient]) from lost
        if missing:
            aggregated_missing.extend(f"{slug}/{k}" for k in missing)
            needed.append(
                requirements.requirement(
                    reason="missing",
                    resource_type="skill",
                    resource_id=skill_uuid,
                    resource_name=str(getattr(descriptor, "name", "") or slug),
                    subject_user_id=user_uuid,
                    requester_user_id=cfg.org_context.user_id,
                    connect_kind="api_key",
                    phase="launch",
                )
            )
            continue

        descriptor.credential_bindings = {
            key: ResolvedCredential(
                credential_id=entry.credential_id,
                definition_key=entry.definition_key,
                env_map=entry.env_map,
                decrypted=entry.decrypted,
            )
            for key, entry in resolved.items()
        }

    if aggregated_missing:
        error = marketplace_credential_required(
            "missing required credential bindings: " + ", ".join(aggregated_missing)
        )
        if not room and requirements.runtime_enabled():
            with requirements.uncounted():
                requirements.attach(error, needed)
            if collect_waitable(needed):
                return
            requirements.count(needed)
        raise error

    if room:
        cfg.room_skill_connections = tuple(pins)


def cleanup_stale_runtime_roots(data_dir: Path, *, retention_seconds: int = 3600) -> int:
    """Remove ``data/runtime/<thread_id>/`` dirs older than the threshold.

    Returns the count of removed dirs (for logging).

    LangGraph thread_id is the per-conversation identifier — once a
    conversation is idle for ``retention_seconds`` (default 1h), the
    on-disk runtime root has nothing to protect. The cleanup is best-
    effort: per-dir failures get logged but don't abort the sweep.

    The function is sync so callers can run it from APScheduler (which
    expects a plain callable) or from a lifespan startup hook.
    """

    runtime_parent = data_dir / "runtime"
    if not runtime_parent.exists():
        return 0
    cutoff = time.time() - retention_seconds
    removed = 0
    for entry in runtime_parent.iterdir():
        if not entry.is_dir():
            continue
        try:
            if entry.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
        except OSError:
            logger.exception("cleanup_stale_runtime_roots failed for entry=%s", entry)
    if removed:
        logger.info(
            "cleanup_stale_runtime_roots removed %d stale dir(s) under %s",
            removed,
            runtime_parent,
        )
    return removed


def cleanup_skill_runtime_roots(*, retention_seconds: int) -> None:
    """Drop stale ``data/runtime/<thread_id>/`` directories.

    BE-S9 — 본문은 ``app.scheduler``에서 이관. Wrapped in a broad
    ``except`` so a single failure doesn't disable the cron.
    """

    try:
        cleanup_stale_runtime_roots(
            _DATA_DIR,
            retention_seconds=retention_seconds,
        )
    except Exception:
        logger.exception("skill runtime root cleanup failed; will retry next run")


__all__ = [
    "ResolvedCredential",
    "SkillExecutionAuditKind",
    "SkillRuntimeDescriptor",
    "SkillToolContext",
    "build_skill_runtime_context",
    "cleanup_skill_runtime_roots",
    "cleanup_stale_runtime_roots",
    "resolve_runtime_credentials",
    "skill_directories",
]
