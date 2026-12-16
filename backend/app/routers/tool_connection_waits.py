"""The connection wait card's read, check and cancel calls (2-7, data "API")."""

from __future__ import annotations

import uuid
from typing import Final

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.rate_limit import caller_key, limiter
from app.schemas.tool_connection_wait import ToolConnectionWaitResponse
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.services.tool_connection_waits import (
    cancel_wait,
    owned_wait,
    request_checks,
    wait_response,
)

router = APIRouter(tags=["tool-connection-waits"])

_PATH = "/api/conversations/{conversation_id}/tool-connection-waits/{wait_id}"

CHECK_RATE: Final = "30/minute"
"""Check requests per caller across all of their waits: each makes a wait due now and
starts its transient count over (2-5), so the limit keeps one caller from filling the
check job's rounds."""
_CHECK_SCOPE: Final = "tool-connection-wait-check"


async def _current(
    db: AsyncSession, context: OrgContext, conversation_id: uuid.UUID, wait_id: uuid.UUID
) -> ToolConnectionWaitResponse:
    conversation, wait = await owned_wait(db, context, conversation_id, wait_id)
    return await wait_response(db, context, conversation, wait)


@router.get(_PATH, response_model=ToolConnectionWaitResponse)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_tool_connection_wait(
    conversation_id: uuid.UUID,
    wait_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> ToolConnectionWaitResponse:
    response.headers["Cache-Control"] = "no-store"
    return await _current(db, context, conversation_id, wait_id)


@router.post(f"{_PATH}/check", response_model=ToolConnectionWaitResponse, status_code=202)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
@limiter.shared_limit(CHECK_RATE, scope=_CHECK_SCOPE, key_func=caller_key(_CHECK_SCOPE))
async def check_tool_connection_wait(
    request: Request,
    conversation_id: uuid.UUID,
    wait_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> ToolConnectionWaitResponse:
    _, wait = await owned_wait(db, context, conversation_id, wait_id)
    await request_checks(db, {wait.id})
    await db.commit()
    return await _current(db, context, conversation_id, wait_id)


@router.post(f"{_PATH}/cancel", response_model=ToolConnectionWaitResponse)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def cancel_tool_connection_wait(
    conversation_id: uuid.UUID,
    wait_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> ToolConnectionWaitResponse:
    await owned_wait(db, context, conversation_id, wait_id)
    canceled = await cancel_wait(
        db, context=context, conversation_id=conversation_id, wait_id=wait_id
    )
    await db.commit()
    if canceled.ended and canceled.executable and canceled.target_kind != "checkpoint":
        await dispatch_next_for_conversation(conversation_id)
    return await _current(db, context, conversation_id, wait_id)
