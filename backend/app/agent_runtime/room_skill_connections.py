"""Room skill credentials are pinned to the executing agent's account and approved link."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, load_only

from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.room_access import room_not_found
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.marketplace.credential_requirements import (
    CredentialRequirement,
    ResolvedCredentialEntry,
    list_bindings,
    open_skill_credentials,
    parse_requirements,
    skill_credential_candidates,
)
from app.models.credential import Credential
from app.models.skill import AgentSkillLink, Skill


@dataclass(frozen=True, slots=True)
class RoomSkillConnection:
    skill_id: UUID
    key: str
    credential_id: UUID
    revision: str | None = None


async def _active_links(
    db: AsyncSession, plan: RuntimeAccessPlan, ids: Iterable[UUID]
) -> dict[UUID, AgentSkillLink]:
    wanted = set(ids)
    if not wanted:
        return {}
    if not wanted.issubset({link.skill_id for link in plan.skill_links}):
        raise room_not_found()
    rows = await db.scalars(
        select(AgentSkillLink)
        .where(
            AgentSkillLink.agent_id == plan.agent.id,
            AgentSkillLink.skill_id.in_(wanted),
            AgentSkillLink.link_status == "active",
        )
        .options(
            load_only(AgentSkillLink.config, raiseload=True),
            joinedload(AgentSkillLink.skill).load_only(
                Skill.user_id,
                Skill.org_id,
                Skill.tenant_id,
                Skill.credential_requirements,
                raiseload=True,
            ),
        )
        .execution_options(populate_existing=True)
    )
    links = {link.skill_id: link for link in rows if link.skill is not None}
    if links.keys() != wanted:
        raise room_not_found()
    return links


async def _candidates(
    db: AsyncSession, plan: RuntimeAccessPlan, link: AgentSkillLink, *, metadata_only: bool
) -> list[tuple[CredentialRequirement, Credential | None]]:
    skill = link.skill
    requirements = parse_requirements(skill)
    if not requirements:
        return []
    origin = plan.subject.context
    account = OrgContext(origin.org_id, origin.tenant_id, plan.subject.account_user_id)
    await require_private_actor(db, account)
    bindings = []
    if (skill.user_id, skill.org_id, skill.tenant_id) == (
        account.user_id,
        account.org_id,
        account.tenant_id,
    ):
        bindings = await list_bindings(db, skill=skill, context=account)
    return await skill_credential_candidates(
        db,
        requirements=requirements,
        bindings=bindings,
        context=account,
        agent_skill_config=link.config,
        metadata_only=metadata_only,
    )


async def resolve_room_skill_credentials(
    db: AsyncSession, plan: RuntimeAccessPlan, skill_id: UUID
) -> tuple[dict[str, ResolvedCredentialEntry], list[str]]:
    """A shared skill may use an explicit connection owned by this run's account."""
    links = await _active_links(db, plan, (skill_id,))
    return await open_skill_credentials(
        await _candidates(db, plan, links[skill_id], metadata_only=False)
    )


async def recheck_skill_connections(
    db: AsyncSession,
    plan: RuntimeAccessPlan,
    skill_ids: tuple[UUID, ...],
    skill_connections: tuple[RoomSkillConnection, ...],
) -> None:
    """Authorize every mounted skill and recheck just the credentials it actually received."""
    links = await _active_links(db, plan, skill_ids)
    by_skill: dict[UUID, set[RoomSkillConnection]] = {}
    for ref in skill_connections:
        if ref.skill_id not in links:
            raise room_not_found()
        by_skill.setdefault(ref.skill_id, set()).add(ref)

    for skill_id, pinned in by_skill.items():
        candidates = await _candidates(db, plan, links[skill_id], metadata_only=True)
        current = {
            RoomSkillConnection(skill_id, req.key, row.id, row.updated_at.isoformat())
            for req, row in candidates
            if row is not None
        }
        if not pinned.issubset(current):
            raise room_not_found()
