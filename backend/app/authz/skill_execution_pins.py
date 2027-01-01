"""Pin the admitted installation, delegation and account without opening credentials."""

from collections.abc import Collection
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_pins import CONNECTED
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import DefinitionPin
from app.exceptions import AppError
from app.models.skill import AgentSkillLink, Skill


async def skill_definition(
    db: AsyncSession,
    ctx: OrgContext,
    subject: UUID,
    link: AgentSkillLink,
    proof: dict[str, Any],
    *,
    statuses: Collection[str] = ("active",),
) -> DefinitionPin:
    from app.chat_recovery.identity import recovery_digest
    from app.marketplace.credential_requirements import (
        parse_requirements,
        run_keys,
    )
    from app.skills.runtime import build_skills_for_agent

    skill = link.skill
    versions = []
    keys = set()
    requirements = parse_requirements(skill)
    if requirements:
        account = replace(ctx, user_id=subject)
        for requirement, source, credential in await run_keys(
            db,
            skill=skill,
            context=account,
            agent_skill_config=link.config,
            statuses=statuses,
        ):
            if credential:
                keys.add(credential.id)
            versions.append(
                (
                    requirement.key,
                    source,
                    str(credential.id) if credential else None,
                    credential.connection_revision if credential else None,
                )
            )
    version = recovery_digest(
        ctx.tenant_id,
        "delegated-skill",
        [
            str(ctx.org_id),
            str(ctx.user_id),
            str(subject),
            str(link.agent_id),
            str(link.delegated_by),
            str(skill.user_id),
            build_skills_for_agent([link]),
            proof,
            versions,
        ],
    )
    return DefinitionPin("skill", link.skill_id, version, link.required, tuple(sorted(keys)))


async def current_skill(
    db: AsyncSession, ctx: OrgContext, subject: UUID, agent_id: UUID, pin: DefinitionPin
) -> bool:
    from app.skills.intake.evidence import verify

    link = await db.scalar(
        select(AgentSkillLink)
        .join(Skill, Skill.id == AgentSkillLink.skill_id)
        .where(
            AgentSkillLink.agent_id == agent_id,
            AgentSkillLink.skill_id == pin.resource_id,
            AgentSkillLink.link_status == "active",
            Skill.tenant_id == ctx.tenant_id,
            Skill.org_id == ctx.org_id,
        )
        .with_for_update(of=[AgentSkillLink, Skill])
        .execution_options(populate_existing=True)
    )
    if not link:
        return False
    try:
        evidence = await verify(db, ctx, link.skill, required=True)
        return bool(
            evidence and pin == await skill_definition(db, ctx, subject, link, evidence.plan())
        )
    except AppError:
        return False


async def skill_usable(
    db: AsyncSession, ctx: OrgContext, subject: UUID, agent_id: UUID, pin: DefinitionPin
) -> bool:
    """For one who reads again what was written with it: whether nothing stops it. The keys that
    its pin names are asked for with the others (``check_access``). An older pin names none: each
    key that the skill asks for has to be connected, and where one is missing now, only the same
    version tells that it was missing then too."""
    from app.marketplace.credential_requirements import parse_requirements, run_keys
    from app.skills.intake.evidence import awaits_inspection, verify

    skill = await db.get_one(Skill, pin.resource_id)
    try:
        evidence = await verify(db, ctx, skill)
    except AppError as held:
        if held.code != "skill_held" or not await awaits_inspection(db, ctx, skill):
            raise
        evidence = None
    if pin.keys is not None or not parse_requirements(skill):
        return True
    link = await db.get(AgentSkillLink, (agent_id, skill.id), populate_existing=True)
    keys = await run_keys(
        db,
        skill=skill,
        context=replace(ctx, user_id=subject),
        agent_skill_config=link.config if link else None,
        statuses=CONNECTED,
    )
    if all(credential for _, _, credential in keys):
        return True
    if not link or not evidence:
        return False
    now = await skill_definition(db, ctx, subject, link, evidence.plan(), statuses=CONNECTED)
    return now.version == pin.version
