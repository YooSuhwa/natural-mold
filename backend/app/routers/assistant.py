"""Bind purpose-specific Assistant chats and create manual handoffs."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import CAP, RES, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.schemas.assistant import (
    AssistantConversationResponse,
    AssistantPanel,
    ManualAgentHandoffRequest,
    ManualAgentHandoffResponse,
)
from app.services.assistant_conversation import bind_assistant_conversation, create_manual_handoff

router = APIRouter(prefix="/api/agents", tags=["assistant"])


@router.post("/manual-handoff", status_code=201, response_model=ManualAgentHandoffResponse)
@authz_policy(CAP("cap_create_agent"))
async def start_manual_handoff(
    data: ManualAgentHandoffRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> ManualAgentHandoffResponse:
    return await create_manual_handoff(db, context, authz, user, request, data)


@router.put(
    "/{agent_id}/assistant/conversation/{panel}", response_model=AssistantConversationResponse
)
@authz_policy(RES("agent", "can_edit", param="agent_id", min_visible="can_run"))
async def bind_assistant_panel(
    agent_id: uuid.UUID,
    panel: AssistantPanel,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> AssistantConversationResponse:
    return await bind_assistant_conversation(db, context, authz, target=agent_id, panel=panel)
