"""Recipient-scoped Room observation and recovery. GETs never submit a command."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import AuthzUnavailable
from app.authz.org_context import OrgContext
from app.authz.policies import RES, authz_policy
from app.dependencies import (
    access_expires_at,
    get_current_user,
    get_db,
    get_org_context,
    verify_csrf,
)
from app.exceptions import AppError
from app.schemas.office_work_record import OfficeWorkRecord
from app.schemas.room_timeline import RoomHistoryPage, RoomReadReport, RoomTimelineSnapshot
from app.schemas.room_work_items import (
    OfficeCollaborationAssignments,
    RoomActiveAssignments,
    RoomAgentWorkPage,
    RoomWorkItemPage,
    WorkGroup,
)
from app.services.room_read_positions import record_room_read
from app.services.room_timeline_stream_capacity import RoomStreamBusy
from app.services.room_timeline_transport import RoomTimelineTransport

router = APIRouter(prefix="/api/rooms/{room_id}", tags=["rooms"])
_READ = RES("room", "can_view", param="room_id", min_visible="can_view")
PageSize = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query()]
_UUID_TEXT = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
OfficeAssignmentIds = Annotated[
    str, Query(min_length=36, max_length=50 * 37 - 1, pattern=rf"^{_UUID_TEXT}(,{_UUID_TEXT})*$")
]
_SSE_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {"description": "Room observation", "content": {"text/event-stream": {}}}
}


@dataclass(frozen=True, slots=True)
class Admission:
    reader: RoomTimelineTransport
    actor: OrgContext
    expires: int


async def _opening(request: Request) -> AsyncIterator[Admission]:
    reader = cast("RoomTimelineTransport", request.app.state.room_timeline)
    capacity = reader.hub.capacity
    try:
        async with capacity.opening():
            async with capacity.database(), asynccontextmanager(get_db)() as db:
                user = await get_current_user(request, db)
                actor = await get_org_context(request, user, db)
                expires = access_expires_at(request, user.id)
            async with capacity.actor(actor.tenant_id, actor.user_id):
                yield Admission(reader, actor, expires)
    except RoomStreamBusy as exc:
        raise HTTPException(
            exc.status, detail={"code": "ROOM_READ_BUSY"}, headers={"Retry-After": "1"}
        ) from None
    except (AuthzUnavailable, DisconnectionError, InterfaceError, OperationalError, PoolTimeout):
        raise _read_unavailable() from None
    except AppError as exc:
        if exc.status != 503:
            raise
        raise _read_unavailable() from None


def _read_unavailable() -> HTTPException:
    return HTTPException(
        503, detail={"code": "AG_UI_READ_UNAVAILABLE"}, headers={"Retry-After": "1"}
    )


Read = Annotated[Admission, Depends(_opening, scope="function")]


@router.get("/snapshot", response_model=RoomTimelineSnapshot, response_model_exclude_none=True)
@authz_policy(_READ)
async def room_snapshot(
    room_id: UUID, opened: Read, response: Response, limit: PageSize = 50
) -> RoomTimelineSnapshot:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.snapshot(opened.actor, opened.expires, room_id, None, limit=limit)


@router.get(
    "/assignments/{assignment_id}/snapshot",
    response_model=RoomTimelineSnapshot,
    response_model_exclude_none=True,
)
@authz_policy(_READ)
async def assignment_snapshot(
    room_id: UUID, assignment_id: UUID, opened: Read, response: Response, limit: PageSize = 50
) -> RoomTimelineSnapshot:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.snapshot(
        opened.actor, opened.expires, room_id, assignment_id, limit=limit
    )


@router.get("/assignments/{assignment_id}/office-record", response_model=OfficeWorkRecord)
@authz_policy(_READ)
async def office_work_record(
    room_id: UUID,
    assignment_id: UUID,
    opened: Read,
    response: Response,
    attempt_no: Annotated[int, Query(ge=1)],
) -> OfficeWorkRecord:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.office_record(
        opened.actor, opened.expires, room_id, assignment_id, attempt_no
    )


@router.get("/assignments", response_model=RoomActiveAssignments, response_model_exclude_none=True)
@authz_policy(_READ)
async def room_active_assignments(
    room_id: UUID,
    opened: Read,
    response: Response,
    active: Literal["true"] = "true",
    include_decisions: bool = False,
    include_collaboration: bool = False,
) -> RoomActiveAssignments:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.active_assignments(
        opened.actor,
        opened.expires,
        room_id,
        include_decisions=include_decisions,
        include_collaboration=include_collaboration,
    )


@router.get("/agents/{agent_id}/assignments", response_model=RoomAgentWorkPage)
@authz_policy(_READ)
async def agent_work_history(
    room_id: UUID,
    agent_id: UUID,
    opened: Read,
    response: Response,
    current: bool = True,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: PageSize = 50,
) -> RoomAgentWorkPage:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.agent_history(
        opened.actor, opened.expires, room_id, agent_id, current, offset, limit
    )


@router.get("/work-items", response_model=RoomWorkItemPage)
@authz_policy(_READ)
async def room_work_items(
    room_id: UUID,
    opened: Read,
    response: Response,
    group: WorkGroup,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: PageSize = 50,
    proposal: UUID | None = None,
    kind: Literal["approval"] | None = None,
) -> RoomWorkItemPage:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.work_items(
        opened.actor, opened.expires, room_id, group, offset, limit, proposal, kind=kind
    )


@router.get("/office-collaboration", response_model_exclude_none=True)
@authz_policy(_READ)
async def office_collaboration(
    room_id: UUID, assignment_ids: OfficeAssignmentIds, opened: Read, response: Response
) -> OfficeCollaborationAssignments:
    response.headers["Cache-Control"] = "private, no-store"
    return await opened.reader.office_collaboration(
        opened.actor, opened.expires, room_id, tuple(UUID(key) for key in assignment_ids.split(","))
    )


@router.get("/history", response_model=RoomHistoryPage, response_model_exclude_none=True)
@authz_policy(_READ)
async def room_history(
    room_id: UUID,
    opened: Read,
    response: Response,
    before: Cursor = None,
    thread: UUID | None = None,
    around: UUID | None = None,
    after: Cursor = None,
    bidirectional: bool = False,
    first_unread: bool = False,
    read_evidence: bool = False,
    viewer_cursor: Cursor = None,
    limit: PageSize = 50,
) -> RoomHistoryPage:
    response.headers["Cache-Control"] = "private, no-store"
    if sum(value is not None for value in (before, around, after)) + first_unread > 1:
        raise AppError("ROOM_PAGE_CONFLICT", "조회할 위치를 하나만 지정해 주세요.", status=422)
    return await opened.reader.snapshot(
        opened.actor,
        opened.expires,
        room_id,
        None,
        before=before,
        thread_id=thread,
        first_unread=first_unread,
        read_evidence=read_evidence,
        viewer_cursor=viewer_cursor,
        bidirectional=bidirectional or thread is not None or after is not None,
        around=around,
        after=after,
        limit=limit,
    )


@router.post("/read", status_code=204)
@authz_policy(_READ)
async def report_room_read(
    room_id: UUID,
    report: RoomReadReport,
    db: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[OrgContext, Depends(get_org_context)],
    _csrf: Annotated[None, Depends(verify_csrf)],
) -> Response:
    await record_room_read(db, actor, room_id, report)
    await db.commit()
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


@router.get("/ag-ui", response_class=StreamingResponse, responses=_SSE_RESPONSE)
@authz_policy(_READ)
async def room_observation(
    room_id: UUID, opened: Read, after: Cursor = None, live_provenance: bool = False
) -> StreamingResponse:
    return await opened.reader.observe(
        opened.actor, opened.expires, room_id, None, after=after, live_provenance=live_provenance
    )


@router.get(
    "/assignments/{assignment_id}/ag-ui", response_class=StreamingResponse, responses=_SSE_RESPONSE
)
@authz_policy(_READ)
async def assignment_observation(
    room_id: UUID, assignment_id: UUID, opened: Read, after: Cursor = None
) -> StreamingResponse:
    return await opened.reader.observe(
        opened.actor, opened.expires, room_id, assignment_id, after=after
    )
