"""Skill → deep-agents runtime dict (moved out of ``service`` for size; re-exported there)."""

from __future__ import annotations

from typing import Any

from app.models.skill import Skill


def to_runtime_dict(skill: Skill) -> dict[str, Any]:
    """Serialize a skill to the dict deep-agents expects.

    ``description`` is included so :func:`app.skills.prompt.build_skills_prompt`
    can render a meaningful "Available Skills" block without re-fetching the
    ORM rows.
    """

    found: dict[str, Any] = {
        "id": str(skill.id),
        "name": skill.name,
        "slug": skill.slug,
        "kind": skill.kind,
        "storage_path": skill.storage_path or "",
        "description": skill.description or "",
        "source_item_id": str(skill.source_marketplace_item_id or ""),
        "source_version_id": str(skill.source_marketplace_version_id or ""),
        "revision_id": str(skill.current_revision_id or ""),
        "installed_sha256": skill.content_hash,
        "is_dirty": skill.is_dirty,
    }
    if skill.approval_default:
        found["approval_default"] = dict(skill.approval_default)
    return found
