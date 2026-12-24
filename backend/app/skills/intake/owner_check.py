"""A skill that uses keys opens someone else's change only after its owner confirms it.

Each version records the changes in it that its owner has not confirmed yet. The inspection
carries them into the decision, so a confirmation holds for exactly those files.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ForbiddenError
from app.models.marketplace import SkillCredentialBinding
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_builder_session import JsonValue
from app.models.skill_intake import SkillIntake
from app.models.skill_revision import SkillRevision
from app.models.user import User

from . import policy
from .evidence import owner

USES_KEYS = "uses_keys"
WAITING = "owner_check"
BY_OTHER = "changed_by_other"
REPLACES = "replaces_skill"


async def uses_keys(db: AsyncSession, skill: Skill) -> bool:
    """Whether the skill asks for a key, or a key is still connected to it."""
    if skill.credential_requirements:
        return True
    connected = select(SkillCredentialBinding.id).filter_by(skill_id=skill.id).limit(1)
    if await db.scalar(connected):
        return True
    links = await db.scalars(select(AgentSkillLink.config).filter_by(skill_id=skill.id))
    return any((config or {}).get("credential_bindings") for config in links)


async def remember_keys(db: AsyncSession, skill: Skill) -> None:
    """Record on the current version, before it changes, whether it used keys."""
    revision = await _revision(db, skill.current_revision_id)
    if revision is None or (revision.metadata_json or {}).get(USES_KEYS):
        return
    used = await uses_keys(db, skill)
    revision.metadata_json = {**(revision.metadata_json or {}), USES_KEYS: used}


async def record_change(
    db: AsyncSession,
    skill: Skill,
    revision_id: UUID,
    *,
    author: UUID,
    parent_id: UUID | None,
    restored_id: UUID | None,
    changes_run: bool,
) -> dict[str, JsonValue]:
    """The new version's record. Without inspection nothing could wait for the owner, so a
    change to what a skill with keys runs is refused there."""
    used = await uses_keys(db, skill)
    parent = await _revision(db, parent_id)
    base = await _revision(db, restored_id) if restored_id else parent
    waiting: list[JsonValue] = []
    if base is not None:
        waiting.extend(await _unconfirmed(db, skill, base, used, base is not parent))
    if author != skill.user_id and (
        used or parent is None or (parent.metadata_json or {}).get(USES_KEYS) is not False
    ):
        tenant = skill.tenant_id
        inspected = tenant and (await policy.current(db, tenant)).mode == "enforce"
        if changes_run and not inspected:
            raise ForbiddenError(
                "skill_owner_required",
                "키를 사용하는 스킬이라 소유자만 내용을 바꿀 수 있어요. 소유자에게 부탁해 주세요.",
            )
        waiting.append(str(revision_id))
    return {USES_KEYS: used, WAITING: waiting}


async def waiting_changes(db: AsyncSession, skill: Skill, **files: str) -> list[str]:
    """Changes in the current version that its owner still has to confirm. A confirmation of
    other ``files`` (their content hash and profile digest) does not count."""
    revision = await _revision(db, skill.current_revision_id)
    if revision is None:
        return []
    return await _unconfirmed(db, skill, revision, await uses_keys(db, skill), **files)


async def replacing(db: AsyncSession, skill: Skill | None) -> dict[str, JsonValue]:
    """What a draft or a marketplace version that replaces ``skill`` asks its owner about."""
    changes = await waiting_changes(db, skill) if skill else []
    return {WAITING: [*changes], REPLACES: str(skill.id)} if skill and changes else {}


async def confirm_replacement(db: AsyncSession, skill: Skill) -> None:
    """The owner confirmed the replacement's files, so its version has nothing left to ask."""
    if revision := await _revision(db, skill.current_revision_id):
        revision.metadata_json = {**(revision.metadata_json or {}), WAITING: []}


async def describe(db: AsyncSession, skill_id: UUID, waiting: list[str]) -> dict:
    """What the owner reads before confirming: who changed what. The versions of an erased
    account were handed to the owner, so nobody is named for them."""
    found = await db.scalars(
        select(SkillRevision)
        .where(
            SkillRevision.skill_id == skill_id,
            SkillRevision.id.in_([UUID(value) for value in waiting]),
        )
        .order_by(SkillRevision.revision_number.desc())
        .limit(20)
    )
    revisions = list(found)
    authors = await db.scalars(select(User).where(User.id.in_([row.user_id for row in revisions])))
    names = {user.id: user.display_name or user.name for user in authors}
    skill = await db.get(Skill, skill_id)
    return {
        "skill_id": skill_id,
        "changes": [
            {
                "revision_id": revision.id,
                "number": revision.revision_number,
                "changed_by": None
                if skill and revision.user_id == skill.user_id
                else names.get(revision.user_id),
                "operation": "tool_requirements"
                if (revision.metadata_json or {}).get("tool_requirements")
                else revision.operation,
                "files": [
                    item["path"]
                    for item in (revision.changed_files or [])[:50]
                    if isinstance(item, dict) and "path" in item
                ],
                "created_at": revision.created_at,
            }
            for revision in revisions
        ],
        "never_asks": bool(skill and (skill.approval_default or {}).get("mode") == "never"),
    }


async def require_stricter_approval(
    db: AsyncSession, skill: Skill, author: UUID, after: dict | None
) -> None:
    """Someone else may make a skill with keys ask more often, never less."""
    before = skill.approval_default
    if (
        author == skill.user_id
        or after == before
        or (after or {}).get("mode") == "always"
        or (before or {}).get("mode") == "never"
        or not await uses_keys(db, skill)
    ):
        return
    raise ForbiddenError(
        "skill_owner_required",
        "키를 사용하는 스킬이라 확인을 줄이는 설정은 소유자만 바꿀 수 있어요.",
    )


def _carried(
    skill: Skill, revision: SkillRevision, used: bool, *, restoring: bool = False
) -> list[str]:
    """The unconfirmed changes in ``revision``. One made before versions recorded them, or
    brought back from when the skill had no key, counts as a change if someone else made it."""
    found = (revision.metadata_json or {}).get(WAITING)
    if isinstance(found, list) and found:
        return [str(value) for value in found]
    unknown = found is None or restoring
    by_other = revision.user_id != skill.user_id or (revision.metadata_json or {}).get(BY_OTHER)
    return [str(revision.id)] if unknown and used and by_other else []


async def _unconfirmed(
    db: AsyncSession,
    skill: Skill,
    revision: SkillRevision,
    used: bool,
    restoring: bool = False,
    /,
    **files: str,
) -> list[str]:
    found = _carried(skill, revision, used, restoring=restoring)
    return [] if found and await _confirmed(db, skill, revision.id, **files) else found


async def _revision(db: AsyncSession, revision_id: UUID | None) -> SkillRevision | None:
    return await db.get(SkillRevision, revision_id) if revision_id else None


async def _confirmed(db: AsyncSession, skill: Skill, revision_id: UUID, **files: str) -> bool:
    """A committed inspection that carried the changes: only its owner could commit it."""
    query = select(SkillIntake.source_ref).filter_by(
        **owner(skill), target_id=skill.id, revision_id=revision_id, state="committed", **files
    )
    return any(ref.get(WAITING) for ref in await db.scalars(query))
