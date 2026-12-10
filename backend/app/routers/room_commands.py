"""Authenticated, CSRF-protected Room commands use a short AG-UI control stream."""

from typing import Annotated
from uuid import UUID

from ag_ui.core import RunAgentInput
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import request_authz_service
from app.authz.org_context import OrgContext
from app.authz.policies import RES, authz_policy
from app.authz.service import AuthzService
from app.dependencies import get_db, get_org_context, verify_csrf
from app.routers.conversation_gate_http import ROOM_COMMAND, BoundedConversationJsonRoute
from app.services.room_commands import submit_room_command

router = APIRouter(tags=["rooms"], route_class=BoundedConversationJsonRoute)


@router.post(
    ROOM_COMMAND,
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
@authz_policy(RES("room", "can_view", param="room_id", min_visible="can_view"))
async def post_room_command(
    room_id: UUID,
    run_input: RunAgentInput,
    db: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[OrgContext, Depends(get_org_context)],
    authz: Annotated[AuthzService, Depends(request_authz_service)],
    _csrf: Annotated[None, Depends(verify_csrf)],
) -> StreamingResponse:
    return await submit_room_command(db, actor, authz, room_id, run_input)
