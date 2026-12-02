"""Project room management and room-scoped participants."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import CANDIDATES, PRIVATE, RES, ResourcePolicy, authz_policy
from app.authz.room_access import authorize_room
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import get_db, get_org_context, verify_csrf
from app.schemas.room import (
    RoomAgentCandidates,
    RoomAgentInvite,
    RoomAgentOut,
    RoomAgentUpdate,
    RoomCreate,
    RoomCreateResult,
    RoomDetail,
    RoomGovernance,
    RoomLifecycle,
    RoomLifecycleCommand,
    RoomPage,
    RoomParticipants,
    RoomUpdate,
)
from app.services import rooms, rooms_participants

router = APIRouter(prefix="/api/rooms", tags=["rooms"])
DB = Annotated[AsyncSession, Depends(get_db)]
Context = Annotated[OrgContext, Depends(get_org_context)]
Authz = Annotated[AuthzService, Depends(get_authz)]
CSRF = Annotated[None, Depends(verify_csrf)]
Search = Annotated[str | None, Query(max_length=200)]
PageSize = Annotated[int, Query(ge=1, le=100)]


def _room(permission: str) -> ResourcePolicy:
    return RES("room", permission, param="room_id", min_visible="can_view")


@router.get("")
@authz_policy(CANDIDATES("room", "can_view"))
async def list_rooms(
    db: DB,
    context: Context,
    authz: Authz,
    search: Search = None,
    archived: bool = False,
    include_archived: bool = False,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: PageSize = 50,
    include_room_id: UUID | None = None,
) -> RoomPage:
    return await rooms.list_page(
        db,
        context,
        authz,
        search=search,
        archived=archived,
        include_archived=include_archived,
        offset=offset,
        limit=limit,
        include_room_id=include_room_id,
    )


@router.post(
    "",
    status_code=201,
    responses={200: {"model": RoomCreateResult}, 202: {"model": RoomCreateResult}},
)
@authz_policy(PRIVATE("rooms"))
async def create_room(
    body: RoomCreate, response: Response, db: DB, context: Context, authz: Authz, _csrf: CSRF
) -> RoomCreateResult:
    result, created = await rooms.create(db, context, authz, body.request_id)
    response.headers["Location"] = f"/api/rooms/{result.id}"
    if result.projection_status == "pending":
        response.status_code = 202
        response.headers["Retry-After"] = "1"
    elif not created:
        response.status_code = 200
    return result


@router.get("/{room_id}")
@authz_policy(_room("can_view"))
async def room_detail(room_id: UUID, db: DB, context: Context, authz: Authz) -> RoomDetail:
    room = await authorize_room(db, context, room_id, authz=authz)
    return await rooms.detail(db, context, room, authz)


@router.patch("/{room_id}")
@authz_policy(_room("can_edit_room"))
async def update_room(
    room_id: UUID, body: RoomUpdate, db: DB, context: Context, authz: Authz, _csrf: CSRF
) -> RoomDetail:
    return await rooms.update(db, context, authz, room_id, body.response_mode)


@router.get("/{room_id}/governance")
@authz_policy(_room("can_govern"))
async def room_governance(room_id: UUID, db: DB, context: Context, authz: Authz) -> RoomGovernance:
    return await rooms.governance(db, context, authz, room_id)


@router.post("/{room_id}/archive")
@authz_policy(_room("can_archive"))
async def archive_room(
    room_id: UUID,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
    body: RoomLifecycleCommand | None = None,
) -> RoomLifecycle:
    return await rooms.set_archived(db, context, authz, room_id, archive=True)


@router.post("/{room_id}/restore")
@authz_policy(_room("can_archive"))
async def restore_room(
    room_id: UUID,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
    body: RoomLifecycleCommand | None = None,
) -> RoomLifecycle:
    return await rooms.set_archived(db, context, authz, room_id, archive=False)


@router.delete("/{room_id}", status_code=204)
@authz_policy(_room("can_delete"))
async def delete_room(
    room_id: UUID, db: DB, context: Context, authz: Authz, _csrf: CSRF
) -> Response:
    await rooms.delete(db, context, authz, room_id)
    return Response(status_code=204)


@router.get("/{room_id}/participants")
@authz_policy(_room("can_view"))
async def room_participants(
    room_id: UUID, db: DB, context: Context, authz: Authz
) -> RoomParticipants:
    room = await authorize_room(db, context, room_id, authz=authz)
    return await rooms_participants.participants(db, context, room, authz)


@router.get("/{room_id}/agent-candidates")
@authz_policy(_room("can_manage_agents"))
async def room_agent_candidates(
    room_id: UUID,
    db: DB,
    context: Context,
    authz: Authz,
    search: Search = None,
    limit: PageSize = 50,
) -> RoomAgentCandidates:
    room = await authorize_room(db, context, room_id, "can_manage_agents", authz=authz)
    rooms.require_writable(room)
    return await rooms_participants.agent_candidates(
        db, context, room, authz, search=search, limit=limit
    )


@router.post("/{room_id}/agents", status_code=201, responses={200: {"model": RoomAgentOut}})
@authz_policy(_room("can_manage_agents"))
async def invite_room_agent(
    room_id: UUID,
    body: RoomAgentInvite,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
) -> RoomAgentOut:
    member, added = await rooms.change_agent(
        db, context, authz, room_id, body.agent_id, body.role, invite=True
    )
    response.status_code = 201 if added else 200
    return member


@router.patch("/{room_id}/agents/{agent_id}")
@authz_policy(_room("can_manage_agents"))
async def change_room_agent_role(
    room_id: UUID,
    agent_id: UUID,
    body: RoomAgentUpdate,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
) -> RoomAgentOut:
    member, _ = await rooms.change_agent(
        db, context, authz, room_id, agent_id, body.role, invite=False
    )
    return member


@router.delete("/{room_id}/agents/{agent_id}", status_code=204)
@authz_policy(_room("can_manage_agents"))
async def remove_room_agent(
    room_id: UUID, agent_id: UUID, db: DB, context: Context, authz: Authz, _csrf: CSRF
) -> Response:
    await rooms.remove_agent(db, context, authz, room_id, agent_id)
    return Response(status_code=204)
