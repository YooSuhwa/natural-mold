"""Manage fixed-owner Room triggers and accept authenticated webhook occurrences."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import request_authz_service
from app.authz.org_context import OrgContext
from app.authz.policies import RES, SHARE_TOKEN, authz_policy
from app.authz.service import AuthzService
from app.database import tenant_session
from app.dependencies import get_db, get_org_context, verify_csrf
from app.rate_limit import limiter
from app.schemas.room_automation import (
    CreatedRoomAutomation,
    RoomAutomationCreate,
    RoomAutomationReceipt,
    RoomAutomationView,
    RoomConnectionOption,
    RoomSignal,
)
from app.services import room_automations
from app.services.room_automation_grants import connection_options

router = APIRouter(tags=["rooms"])
MANAGE = RES("room", "can_manage_work", param="room_id", min_visible="can_view")
DB = Annotated[AsyncSession, Depends(get_db)]
Actor = Annotated[OrgContext, Depends(get_org_context)]
Authz = Annotated[AuthzService, Depends(request_authz_service)]
Csrf = Annotated[None, Depends(verify_csrf)]
PATH = "/api/rooms/{room_id}/automations"


@router.get(PATH + "/agents")
@authz_policy(MANAGE)
async def room_automation_agents(room_id: UUID, db: DB, actor: Actor, authz: Authz) -> list[UUID]:
    return await room_automations.fixed_agents(db, actor, room_id, authz)


@router.get(PATH + "/occurrences")
@authz_policy(MANAGE)
async def room_automation_occurrences(
    room_id: UUID, db: DB, actor: Actor, authz: Authz
) -> list[RoomAutomationReceipt]:
    return await room_automations.recent_occurrences(db, actor, room_id, authz)


@router.get(PATH + "/agents/{agent_id}/connections")
@authz_policy(MANAGE)
async def room_automation_connections(
    room_id: UUID, agent_id: UUID, db: DB, actor: Actor, authz: Authz
) -> list[RoomConnectionOption]:
    return await connection_options(db, actor, room_id, agent_id, authz)


@router.get(PATH)
@authz_policy(MANAGE)
async def list_room_automations(
    room_id: UUID, db: DB, actor: Actor, authz: Authz
) -> list[RoomAutomationView]:
    return await room_automations.list_owned(db, actor, room_id, authz)


@router.post(PATH, status_code=201)
@authz_policy(MANAGE)
async def create_room_automation(
    room_id: UUID,
    data: RoomAutomationCreate,
    response: Response,
    db: DB,
    actor: Actor,
    authz: Authz,
    _csrf: Csrf,
) -> CreatedRoomAutomation:
    result = await room_automations.create(db, actor, room_id, data, authz)
    await db.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.post(PATH + "/{automation_id}/stop")
@authz_policy(MANAGE)
async def stop_room_automation(
    room_id: UUID, automation_id: UUID, db: DB, actor: Actor, authz: Authz, _csrf: Csrf
) -> RoomAutomationView:
    result = await room_automations.stop(db, actor, room_id, automation_id, authz)
    await db.commit()
    return result


def _hook_key(request: Request) -> str:
    return f"room-hook:{request.path_params['automation_id']}"


@router.post("/hooks/rooms/{automation_id}", status_code=202)
@limiter.limit("30/minute", key_func=_hook_key)
@authz_policy(SHARE_TOKEN())
async def receive_room_webhook(
    request: Request,
    automation_id: UUID,
    data: RoomSignal,
    authz: Authz,
    authorization: Annotated[str | None, Header()] = None,
) -> RoomAutomationReceipt:
    scheme, _, token = (authorization or "").partition(" ")
    bearer = token if scheme.lower() == "bearer" else ""
    actor = await room_automations.locate_webhook(automation_id, bearer)
    async with tenant_session(actor) as db:
        result = await room_automations.fire(
            db, actor, automation_id, data.event_id, authz, bearer=bearer
        )
        await db.commit()
        return result
