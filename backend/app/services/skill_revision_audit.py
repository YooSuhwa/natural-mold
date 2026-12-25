from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.models.skill import Skill
from app.models.skill_revision import SkillRevision
from app.services import audit_service


async def record_change_event(
    db: AsyncSession,
    user: CurrentUser,
    *,
    owner_id: UUID,
    target_name: str | None = None,
    **event: Any,
) -> None:
    """A change to a skill. Its owner finds it in their own activity whoever made it."""
    if owner_id == user.id:
        await audit_service.record_self_event(db, user, target_name=target_name, **event)
        return
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=owner_id,
        target_owner_user_id=owner_id,
        target_name_snapshot=target_name,
        outcome="success",
        **event,
    )


async def record_revision_create_audit(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    revision: SkillRevision,
) -> None:
    owner_id = await db.scalar(select(Skill.user_id).where(Skill.id == revision.skill_id))
    await record_change_event(
        db,
        user,
        owner_id=owner_id or user.id,
        action="skill_revision.create",
        target_type="skill_revision",
        target_id=revision.id,
        request=request,
        metadata={
            "skill_id": str(revision.skill_id),
            "revision_number": revision.revision_number,
            "operation": revision.operation,
            "content_hash": revision.content_hash,
            "file_count": revision.file_count,
        },
    )
