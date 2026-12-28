"""Agent readiness check routes (plan 12.3; G-01).

* ``GET /api/agents/{agent_id}/readiness?source=CHAT``: ``RES(agent, can_run)`` — the run
  loader's 404 (hidden) / 403 ``permission_required`` (visible only); never cached.
* ``POST /api/agents/readiness-summary``: ``CANDIDATES(agent, can_run)`` — at most 50 ids;
  agents the caller may not run are left out (cached the same way); 60 s cache per caller
  and agent; ``SUMMARY_RATE`` per caller (slowapi limiter). A read, but
  POST with a body, so it keeps the CSRF guard like every other POST.
* ``POST /api/agents/{agent_id}/readiness/notify-owner``: ``RES(agent, can_run)`` (G-04,
  S21 "소유자에게 알림"): ``connection.owner_needed`` to the owners of the
  ``owner_must_connect`` credentials (merged per credential for 24 hours), written in the
  owner's company session; 202 with the number of notices written (0: none could be).
* ``GET /api/agents/{agent_id}/skills/{skill_id}/run-keys``: ``RES(agent, can_run)`` plus the
  skill's ``can_use``: the keys the caller's run of this agent gives the skill (the key the
  agent pins for it, else the caller's saved key), so a card judges a saved key as the run does.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.notification_events import owner_needed_count
from app.authz.org_context import OrgContext
from app.authz.policies import CANDIDATES, RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.skill_access import authorize_skill
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import agent_not_found, skill_not_found
from app.marketplace import credential_requirements
from app.rate_limit import caller_key, limiter
from app.schemas.readiness import (
    AgentReadinessResponse,
    OwnerNotifyResponse,
    ReadinessSummary,
    ReadinessSummaryRequest,
)
from app.schemas.skill import SkillRunKeyOut, SkillRunKeysOut
from app.services import readiness_service
from app.services.chat.run_agents import get_run_agent_with_tools

router = APIRouter(prefix="/api/agents", tags=["agents"])
SUMMARY_RATE = "60/minute"
NOTIFY_RATE = "10/minute"


caller_rate_key = caller_key("readiness-summary")


@router.post(
    "/readiness-summary",
    response_model=dict[uuid.UUID, ReadinessSummary],
)
@authz_policy(CANDIDATES("agent", "can_run"))
@limiter.limit(SUMMARY_RATE, key_func=caller_rate_key)
async def readiness_summary(
    request: Request,
    data: ReadinessSummaryRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    return await readiness_service.summaries(db, authz, context, data.agent_ids)


@router.get(
    "/{agent_id}/readiness",
    response_model=AgentReadinessResponse,
    response_model_exclude_none=True,
)
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def get_agent_readiness(
    agent_id: uuid.UUID,
    source: Literal["CHAT"] = Query("CHAT"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
):
    readiness = await readiness_service.assess_agent(db, authz, context, agent_id)
    from app.services.search_readiness import describe_search_accounts
    from app.services.skill_tool_readiness import offer_tools

    await offer_tools(db, authz, context, readiness)
    body = readiness_service.present(readiness)
    if readiness.can_view_config:
        await describe_search_accounts(db, context, readiness.agent, body["items"])
    return body


@router.post(
    "/{agent_id}/readiness/notify-owner",
    response_model=OwnerNotifyResponse,
    status_code=202,
)
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
@limiter.limit(NOTIFY_RATE, key_func=caller_rate_key)
async def notify_readiness_owner(
    request: Request,
    agent_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    readiness = await readiness_service.assess_agent(
        db, authz, context, agent_id, with_visibility=False
    )
    owners = {
        item.owner_credential
        for item in readiness.items
        if item.result == "owner_must_connect" and item.owner_credential is not None
    }
    return OwnerNotifyResponse(notified=await owner_needed_count(owners))


@router.get("/{agent_id}/skills/{skill_id}/run-keys", response_model=SkillRunKeysOut)
@authz_policy(RES("agent", "can_run", param="agent_id", min_visible="can_run"))
async def get_skill_run_keys(
    agent_id: uuid.UUID,
    skill_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> SkillRunKeysOut:
    agent = await get_run_agent_with_tools(db, agent_id, context)
    if agent is None:
        raise agent_not_found()
    link = next((row for row in agent.skill_links if row.skill_id == skill_id), None)
    if link is None:
        raise skill_not_found()
    skill = await authorize_skill(db, authz, context, skill_id, "can_use")
    rows = await credential_requirements.run_keys(
        db,
        skill=skill,
        context=context,
        agent_skill_config=link.config if isinstance(link.config, dict) else None,
    )
    keys = [
        SkillRunKeyOut(
            requirement_key=req.key,
            required=req.required,
            source=source,
            credential_id=credential.id if credential is not None else None,
        )
        for req, source, credential in rows
    ]
    return SkillRunKeysOut(
        ready=all(key.credential_id is not None for key in keys if key.required), keys=keys
    )
