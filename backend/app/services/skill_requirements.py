"""Only the editor sees local targets. A package cannot grant itself access."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.authz.attach_rules import require_attachable
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.registration_state import registered
from app.authz.service import AuthzService
from app.authz.tool_blocks import blocked_tool_ids
from app.authz.tool_definitions import DefinitionPin
from app.exceptions import AppError
from app.mcp import review
from app.models.agent import Agent
from app.models.installation_plan import SkillToolRequirement as Row
from app.models.mcp_tool import McpTool
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import Tool
from app.schemas.tool_requirements import Requirement, Requirements, RequirementView
from app.services.agent_binding_service import (
    _validate_mcp_tool_ids_owned,
    _validate_tool_ids_owned,
)
from app.services.skill_revision_mutations import create_manual_revision, prepare_mutation_parent
from app.skills.change_scope import SkillScope, load_for_change, member_of


async def rows(db: AsyncSession, revision_id: UUID | None) -> list[Row]:
    if not revision_id:
        return []
    return list(
        await db.scalars(
            select(Row).filter_by(skill_revision_id=revision_id).order_by(Row.logical_key)
        )
    )


async def inherit(db: AsyncSession, skill: Skill, old: UUID | None, new: UUID) -> None:
    if not old or not skill.org_id:
        return
    for r in await rows(db, old):
        if (skill.tenant_id, skill.org_id) != (r.tenant_id, r.org_id):
            raise authorization_error("not_found")
        db.add(
            Row(
                skill_revision_id=new,
                tenant_id=r.tenant_id,
                org_id=r.org_id,
                definition_digest=r.definition_digest,
                **Requirement.model_validate(r).model_dump(),
            )
        )


async def requirement_version(db: AsyncSession, ctx: OrgContext, r: Requirement) -> str:
    key = r.target_id
    if r.kind == "mcp":
        await _validate_mcp_tool_ids_owned(db, [key], ctx)
        await require_attachable(db, ctx, mcp_tool_ids=[key])
        mcp = await db.get_one(
            McpTool, key, options=[joinedload(McpTool.server)], populate_existing=True
        )
        if not review.is_usable(mcp) or await blocked_tool_ids(db, ctx.org_id, ctx.user_id, [key]):
            raise HTTPException(409, "승인된 도구를 선택해 주세요.")
        return DefinitionPin.mcp(ctx.tenant_id, mcp, mcp.server, r.required).version
    await _validate_tool_ids_owned(db, [key], ctx)
    await require_attachable(db, ctx, tool_ids=[key])
    tool = await db.get_one(Tool, key, populate_existing=True)
    if not tool.enabled or not registered(tool):
        raise HTTPException(409, "사용 가능한 도구를 선택해 주세요.")
    return DefinitionPin.function(ctx.tenant_id, tool, r.required).version


def tag(skill: Skill) -> str:
    return '"' + str(skill.current_revision_id or skill.updated_at.isoformat()) + '"'


async def view(
    db: AsyncSession, skill: Skill, ctx: OrgContext, authz: AuthzService
) -> RequirementView:
    from app.skills.catalog_bindings import declared_tools

    count = await db.scalar(
        select(func.count())
        .select_from(AgentSkillLink)
        .join(Agent, AgentSkillLink.agent_id == Agent.id)
        .where(
            Agent.tenant_id == ctx.tenant_id,
            Agent.org_id == ctx.org_id,
            AgentSkillLink.skill_id == skill.id,
        )
    )
    result = []
    unresolved = {}
    for row in await rows(db, skill.current_revision_id):
        value = Requirement.model_validate(row)
        try:
            current = await requirement_version(db, ctx, value)
        except (AppError, HTTPException) as error:
            code = error.status if isinstance(error, AppError) else error.status_code
            if code not in {400, 403, 404, 409}:
                raise
            unresolved[row.logical_key] = "unavailable"
            continue
        if current != row.definition_digest:
            unresolved[row.logical_key] = "definition_changed"
        else:
            unresolved[row.logical_key] = "inspection_required"
        result.append(value)
    declared, turned_off = await declared_tools(db, ctx, skill, authz, result)
    return RequirementView(
        etag=tag(skill),
        revision_id=skill.current_revision_id,
        affected_links=count or 0,
        requirements=result,
        unresolved=unresolved,
        declared=declared,
        turned_off=turned_off,
    )


async def save(
    db: AsyncSession, skill: Skill, scope: SkillScope, body: Requirements, version: str | None
):
    from app.services.skill_revision_mutations import lock_skill_for_mutation

    skill = await lock_skill_for_mutation(db, skill=skill)
    if tag(skill) != version:
        raise authorization_error("stale_version")
    ctx = member_of(scope)
    skill = await load_for_change(db, skill.id, scope)
    versions = {r.logical_key: await requirement_version(db, ctx, r) for r in body.requirements}
    parent = await prepare_mutation_parent(db, skill=skill, user_id=ctx.user_id)
    revision = await create_manual_revision(
        db,
        skill=skill,
        user_id=ctx.user_id,
        operation="manual_metadata_update",
        parent_revision_id=parent.parent_revision_id,
        metadata_json={"tool_requirements": True},
        replace_requirements=True,
    )
    for r in body.requirements:
        db.add(
            Row(
                skill_revision_id=revision.id,
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                definition_digest=versions[r.logical_key],
                **r.model_dump(),
            )
        )
    await db.flush()
    return parent, revision
