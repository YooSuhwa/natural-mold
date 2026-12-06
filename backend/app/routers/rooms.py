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
from app.schemas.office_appearance import (
    AgentOfficeAppearance,
    OfficeRoomRoster,
    SaveOfficeAppearance,
)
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
from app.schemas.room_authors import ParticipantKind, RoomAuthorRoster
from app.services import (
    office_appearance,
    office_roster,
    room_author_avatars,
    room_authors,
    rooms,
    rooms_participants,
)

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
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    search: Search = None,
    archived: bool = False,
    include_archived: bool = False,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: PageSize = 50,
    include_room_id: UUID | None = None,
    activity: bool = False,
    attention: bool = False,
) -> RoomPage:
    response.headers["Cache-Control"] = "private, no-store"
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
        activity=activity,
        attention=attention,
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
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Location"] = f"/api/rooms/{result.id}"
    if result.projection_status == "pending":
        response.status_code = 202
        response.headers["Retry-After"] = "1"
    elif not created:
        response.status_code = 200
    return result


@router.get("/{room_id}")
@authz_policy(_room("can_view"))
async def room_detail(
    room_id: UUID, response: Response, db: DB, context: Context, authz: Authz
) -> RoomDetail:
    response.headers["Cache-Control"] = "private, no-store"
    room = await authorize_room(db, context, room_id, authz=authz)
    return await rooms.detail(db, context, room, authz)


@router.patch("/{room_id}")
@authz_policy(_room("can_edit_room"))
async def update_room(
    room_id: UUID,
    body: RoomUpdate,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
) -> RoomDetail:
    response.headers["Cache-Control"] = "private, no-store"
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
    room_id: UUID, db: DB, context: Context, authz: Authz, response: Response
) -> RoomParticipants:
    room = await authorize_room(db, context, room_id, authz=authz)
    response.headers["Cache-Control"] = "private, no-store"
    return await rooms_participants.participants(db, context, room, authz, standalone=True)


@router.get("/{room_id}/authors", response_model_exclude_none=True)
@authz_policy(_room("can_view"))
async def room_authors_roster(
    room_id: UUID, db: DB, context: Context, authz: Authz, response: Response
) -> RoomAuthorRoster:
    room = await authorize_room(db, context, room_id, authz=authz)
    directory = await room_authors.load_room_authors(db, context, room, authz)
    response.headers["Cache-Control"] = "private, no-store"
    return RoomAuthorRoster(participants=directory.roster)


@router.get(
    "/{room_id}/authors/{kind}/{member_id}/avatar",
    response_class=Response,
    responses={
        200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
@authz_policy(_room("can_view"))
async def room_author_avatar(
    room_id: UUID,
    kind: ParticipantKind,
    member_id: UUID,
    db: DB,
    context: Context,
    authz: Authz,
    v: Annotated[str | None, Query(pattern=r"^[0-9a-f]{16}$")] = None,
) -> Response:
    room = await authorize_room(db, context, room_id, authz=authz)
    content, mime = await room_author_avatars.read_room_avatar(
        db, context, room, authz, kind, member_id, version=v
    )
    return Response(
        content,
        media_type=mime,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{room_id}/agent-candidates")
@authz_policy(_room("can_manage_agents"))
async def room_agent_candidates(
    room_id: UUID,
    db: DB,
    context: Context,
    authz: Authz,
    response: Response,
    search: Search = None,
    limit: PageSize = 50,
    agent_id: UUID | None = None,
) -> RoomAgentCandidates:
    room = await authorize_room(db, context, room_id, "can_manage_agents", authz=authz)
    rooms.require_writable(room)
    response.headers["Cache-Control"] = "private, no-store"
    return await rooms_participants.agent_candidates(
        db, context, room, authz, search=search, limit=limit, standalone=True, candidate_id=agent_id
    )


@router.get("/{room_id}/agents/{agent_id}/appearance")
@authz_policy(_room("can_view"))
async def read_office_appearance(
    room_id: UUID, agent_id: UUID, response: Response, db: DB, context: Context, authz: Authz
) -> AgentOfficeAppearance:
    response.headers["Cache-Control"] = "private, no-store"
    return await office_appearance.read(db, context, authz, room_id, agent_id)


@router.get("/{room_id}/office-roster")
@authz_policy(_room("can_view"))
async def read_office_roster(
    room_id: UUID, response: Response, db: DB, context: Context, authz: Authz
) -> OfficeRoomRoster:
    response.headers["Cache-Control"] = "private, no-store"
    return await office_roster.read(db, context, authz, room_id)


@router.put("/{room_id}/agents/{agent_id}/appearance")
@authz_policy(_room("can_view"))
async def save_office_appearance(
    room_id: UUID,
    agent_id: UUID,
    body: SaveOfficeAppearance,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    _csrf: CSRF,
) -> AgentOfficeAppearance:
    response.headers["Cache-Control"] = "private, no-store"
    return await office_appearance.save(db, context, authz, room_id, agent_id, body)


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
        db,
        context,
        authz,
        room_id,
        agent_id,
        body.role,
        invite=False,
        is_team_lead=body.is_team_lead,
    )
    return member


@router.delete("/{room_id}/agents/{agent_id}", status_code=204)
@authz_policy(_room("can_manage_agents"))
async def remove_room_agent(
    room_id: UUID, agent_id: UUID, db: DB, context: Context, authz: Authz, _csrf: CSRF
) -> Response:
    await rooms.remove_agent(db, context, authz, room_id, agent_id)
    return Response(status_code=204)
