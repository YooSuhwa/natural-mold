"""Pin the admitted installation, delegation and account without opening credentials."""

from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.tool_definitions import DefinitionPin
from app.exceptions import AppError
from app.models.skill import AgentSkillLink, Skill


async def skill_definition(
    db: AsyncSession, ctx: OrgContext, subject: UUID, link: AgentSkillLink, proof: dict[str, Any]
) -> DefinitionPin:
    from app.chat_recovery.identity import recovery_digest
    from app.marketplace.credential_requirements import (
        parse_requirements,
        run_keys,
    )
    from app.skills.runtime import build_skills_for_agent

    skill = link.skill
    versions = []
    requirements = parse_requirements(skill)
    if requirements:
        account = replace(ctx, user_id=subject)
        for requirement, source, credential in await run_keys(
            db,
            skill=skill,
            context=account,
            agent_skill_config=link.config,
        ):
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
    return DefinitionPin("skill", link.skill_id, version, link.required)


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
