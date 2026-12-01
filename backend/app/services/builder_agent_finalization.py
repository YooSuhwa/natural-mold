"""Conversational builder Agent finalization ingress (split from ``builder_service``)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent_runtime.identity import AGENT_IDENTITY_PER_USER, validate_identity_mode
from app.agent_runtime.middleware_registry import is_offered
from app.authz import registration
from app.authz.agent_delegations import (
    added_keys,
    commit_and_apply,
    lock_delegations,
    sync_agent_delegations,
)
from app.authz.attach_rules import require_attachable
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import require_execution_prefix
from app.authz.organization_execution_prefix import mark_org_writer
from app.authz.resource_lifecycle import on_resource_created
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scope_predicate, private_scoped
from app.authz.service import AuthzService
from app.error_codes import (
    no_draft_config,
    session_confirming,
    session_not_found,
    session_not_preview,
)
from app.exceptions import ValidationError
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.models.mcp_tool import AgentMcpToolLink
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink
from app.schemas.builder import BuilderStatus
from app.services.builder_resource_resolution import _resolve_tools
from app.services.builder_session_service import get_session
from app.services.model_service import resolve_model

logger = logging.getLogger("app.services.builder_service")


async def confirm_build(
    db: AsyncSession,
    session_id: uuid.UUID,
    context: OrgContext,
    *,
    authz: AuthzService | None = None,
) -> Agent:
    """Commit one agent and its authorization projection with the session result."""
    if await get_session(db, session_id, context) is None:
        raise session_not_found()
    mark_org_writer(db)
    await require_execution_prefix(db, context)
    authz = authz or runtime_authz()
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    session = await db.scalar(
        private_scoped(
            select(BuilderSession).where(BuilderSession.id == session_id), BuilderSession, context
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if session is None:
        raise session_not_found()

    image_url = (session.draft_config or {}).get("image_url")
    agent_id = session.agent_id
    if agent_id is None:
        if session.status == BuilderStatus.CONFIRMING:
            raise session_confirming()
        if session.status != BuilderStatus.PREVIEW:
            raise session_not_preview()
        config = session.draft_config
        if not config:
            raise no_draft_config()
        agent = await _create_agent_from_draft(db, session, context, config)
        agent_id = agent.id
        created = await on_resource_created(db, agent, mode=authz.mode)
        await commit_and_apply(db, authz, created)
    else:
        # Repair sessions whose old image transfer rolled back the status after creation.
        session.status = BuilderStatus.COMPLETED
        session.error_message = None
        await db.commit()
    agent = await _load_confirmed_agent(db, agent_id, context)
    if image_url and agent.image_path is None:
        await _transfer_builder_image(db, session_id, agent_id, image_url, context)
        agent = await _load_confirmed_agent(db, agent_id, context)
    return agent


async def _create_agent_from_draft(
    db: AsyncSession, session: BuilderSession, context: OrgContext, config: dict[str, Any]
) -> Agent:
    # 모델 매칭 — strict 조회 실패 시 fallback
    model_name = config.get("model_name", "")
    model = await resolve_model(db, model_name, strict=True) if model_name else None
    if not model:
        # strict 실패 → default 모델로 fallback
        model = await resolve_model(db, "", strict=False)
    if not model:
        # default도 없으면 → DB의 아무 모델 사용
        from app.models.model import Model as ModelORM

        any_result = await db.execute(select(ModelORM).limit(1))
        model = any_result.scalar_one_or_none()
    if not model:
        raise ValidationError(
            "MODEL_NOT_FOUND",
            "사용 가능한 모델이 없습니다. 모델 설정 페이지에서 모델을 등록해주세요.",
        )

    # 항목 매칭 — 이름으로 Tool / McpTool / Skill 3-way 분리 조회
    tools_to_link, mcp_tools_to_link, skills_to_link = await _resolve_tools(
        db, context, config.get("tools", [])
    )

    await registration.admit(db, context, "agent")
    # D17 (E-06): account-carrying tools/MCP servers need can_share unless owned.
    await require_attachable(
        db,
        context,
        tool_ids=[t.id for t in tools_to_link],
        mcp_tool_ids=[mt.id for mt in mcp_tools_to_link],
    )
    # 에이전트 생성
    agent = Agent(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        name=config.get("name_ko") or config.get("name", "새 에이전트"),
        description=config.get("description", ""),
        system_prompt=config.get("system_prompt", ""),
        model_id=model.id,
        identity_mode=validate_identity_mode(
            config.get("identity_mode") or AGENT_IDENTITY_PER_USER
        ),
        # Only types the settings picker offers: the builder model may write a name the
        # catalog lacks or a type the runtime installs itself, and neither would run.
        middleware_configs=[
            {"type": mw_name, "params": {}}
            for mw_name in config.get("middlewares", [])
            if is_offered(mw_name)
        ],
    )
    actor = context.user_id  # F-02: delegator of the links (10.6)
    agent.tool_links = [AgentToolLink(tool_id=t.id, delegated_by=actor) for t in tools_to_link]
    agent.mcp_tool_links = [
        AgentMcpToolLink(mcp_tool_id=mt.id, delegated_by=actor) for mt in mcp_tools_to_link
    ]
    agent.skill_links = [AgentSkillLink(skill_id=s.id, delegated_by=actor) for s in skills_to_link]
    await lock_delegations(db, context)  # E-02 order: org row before the agent/link writes
    db.add(agent)
    await db.flush()  # agent.id 할당을 위해 flush 필요

    added = await added_keys(
        db,
        tool_ids=[t.id for t in tools_to_link],
        mcp_tool_ids=[mt.id for mt in mcp_tools_to_link],
        skill_ids=[s.id for s in skills_to_link],
    )
    await sync_agent_delegations(db, context, agent.id, added=added)  # F-02: 위임 기록
    session.status = BuilderStatus.COMPLETED
    session.agent_id = agent.id
    session.error_message = None
    return agent


async def _load_confirmed_agent(
    db: AsyncSession, agent_id: uuid.UUID, context: OrgContext
) -> Agent:
    result = await db.execute(
        select(Agent)
        .where(Agent.id == agent_id, private_scope_predicate(Agent, context))
        .options(
            selectinload(Agent.model),
            selectinload(Agent.tool_links).selectinload(AgentToolLink.tool),
            selectinload(Agent.mcp_tool_links).selectinload(AgentMcpToolLink.mcp_tool),
            selectinload(Agent.skill_links).selectinload(AgentSkillLink.skill),
        )
    )
    return result.scalar_one()


def _transfer_builder_image_sync(
    session_id: uuid.UUID, agent_id: uuid.UUID, public_url: str
) -> str | None:
    import shutil
    from pathlib import Path
    from tempfile import NamedTemporaryFile

    from app.agent_runtime.builder_v3.image_gen import resolve_local_path
    from app.services.agent_image_paths import agent_image_dir

    src = resolve_local_path(str(session_id), Path(public_url).name)
    if src is None:
        logger.warning("Builder image source not found for session %s", session_id)
        return None

    dest_dir = agent_image_dir() / str(agent_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"avatar.builder{src.suffix}"
    with NamedTemporaryFile(dir=dest_dir, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        shutil.copyfile(src, temporary_path)
        temporary_path.replace(dest)
    finally:
        temporary_path.unlink(missing_ok=True)
    return str(dest)


async def _transfer_builder_image(
    db: AsyncSession,
    session_id: uuid.UUID,
    agent_id: uuid.UUID,
    public_url: str,
    context: OrgContext,
) -> None:
    """Commit the image link before removing the retry source."""
    import shutil
    from pathlib import Path

    from app.agent_runtime.builder_v3.image_gen import resolve_local_path

    try:
        path = await asyncio.to_thread(
            _transfer_builder_image_sync, session_id, agent_id, public_url
        )
        if path is None:
            return
        await db.execute(
            update(Agent)
            .where(
                Agent.id == agent_id,
                Agent.image_path.is_(None),
                private_scope_predicate(Agent, context),
            )
            .values(image_path=path)
        )
        await db.commit()
        src = resolve_local_path(str(session_id), Path(public_url).name)
        if src is not None and src.parent.name == str(session_id):
            await asyncio.to_thread(shutil.rmtree, src.parent, ignore_errors=True)
    except Exception:
        await db.rollback()
        logger.warning("Builder image transfer deferred for session %s", session_id, exc_info=True)
