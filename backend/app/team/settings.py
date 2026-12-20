from dataclasses import replace
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.feature_settings import REGISTRY, TEAM_PARENT, TEAM_PEER, decide, load_stored
from app.models.agent import Agent
from app.models.team import TeamSetting
from app.team.contract import Grants


class TeamPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    team_parent: StrictBool | None
    team_peer: StrictBool | None


class TeamPolicyView(TeamPolicy):
    budget_enabled: bool
    ceiling: Grants
    effective: Grants


async def read_policy(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, *, history: bool = False
) -> TeamPolicyView:
    stored = await load_stored(db, ctx)

    def enabled(key: str) -> bool:
        if history:
            policy = replace(REGISTRY[key], prerequisite_flag=None)
            return decide(key, stored, registry={key: policy}).value is True
        return decide(key, stored).value is True

    ceiling = Grants(enabled(TEAM_PARENT), enabled(TEAM_PEER))
    row = await db.scalar(
        select(TeamSetting)
        .filter_by(
            tenant_id=ctx.tenant_id, org_id=ctx.org_id, user_id=ctx.user_id, agent_id=agent_id
        )
        .order_by(TeamSetting.revision.desc())
        .limit(1)
    )
    parent = row.team_parent if row else None
    peer = row.team_peer if row else None
    return TeamPolicyView(
        revision=row.revision if row else 0,
        team_parent=parent,
        team_peer=peer,
        budget_enabled=bool(settings.team_messaging_budget),
        ceiling=ceiling,
        effective=Grants(
            ceiling.team_parent and parent is not False, ceiling.team_peer and peer is not False
        ),
    )


async def save_policy(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, patch: TeamPolicy
) -> TeamPolicyView:
    agent = await db.scalar(
        select(Agent.id)
        .filter_by(id=agent_id, user_id=ctx.user_id, org_id=ctx.org_id, tenant_id=ctx.tenant_id)
        .with_for_update()
    )
    if not agent:
        raise HTTPException(404, "에이전트를 찾을 수 없어요.")
    current = await read_policy(db, ctx, agent_id)
    if current.revision != patch.revision:
        raise HTTPException(409, "설정이 변경됐어요. 새로고침한 뒤 다시 시도해 주세요.")
    if (patch.team_parent and not current.team_parent and not current.ceiling.team_parent) or (
        patch.team_peer and not current.team_peer and not current.ceiling.team_peer
    ):
        raise HTTPException(422, "상위 설정에서 허용한 방향만 켤 수 있어요.")
    db.add(
        TeamSetting(
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            agent_id=agent_id,
            revision=current.revision + 1,
            team_parent=patch.team_parent,
            team_peer=patch.team_peer,
        )
    )
    await db.flush()
    if current.team_parent is not False and patch.team_parent is False:
        from app.team.lifecycle import revoke_pending

        await revoke_pending(db, ctx, agent_id)
    return await read_policy(db, ctx, agent_id)
