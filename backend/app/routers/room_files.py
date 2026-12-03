"""Authenticated, non-cacheable access to checked Room file versions."""

import re
from typing import Annotated, Any
from urllib.parse import quote, unquote_to_bytes
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response

from app.authz.policies import RES, ResourcePolicy, authz_policy
from app.conversation_gate.room_files import MAX_ROOM_FILE_BYTES, InspectedRoomFile
from app.exceptions import AppError
from app.routers.rooms import CSRF, DB, Authz, Context
from app.schemas.room_files import (
    PublishRoomFile,
    RenameRoomFile,
    RoomFilePage,
    RoomPublishedFilePage,
    RoomPublishedFileView,
)
from app.services import room_file_candidates as candidates
from app.services import room_file_publications as files
from app.services.room_file_access import access_file_room
from app.services.room_file_names import rename_file

router = APIRouter(prefix="/api/rooms/{room_id}/files", tags=["room-files"])
CommandId = Annotated[UUID, Header(alias="X-Client-Request-Id")]
NO_STORE = "private, no-store"
FILE_MEDIA = ("text/plain", "text/markdown")
FILE_BYTES = {media: {"schema": {"type": "string", "format": "binary"}} for media in FILE_MEDIA}
READ_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "Checked UTF-8 file bytes.",
        "content": FILE_BYTES,
        "headers": {
            "Cache-Control": {"schema": {"type": "string", "const": NO_STORE}},
            "Content-Disposition": {"schema": {"type": "string"}},
        },
    },
    404: {"description": "File unavailable to the current member."},
    422: {"description": "The file failed the current content policy."},
    503: {"description": "The content policy or storage provider is unavailable."},
}
PUBLICATION_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"model": RoomPublishedFileView, "description": "Previously published file version."},
    404: {"description": "Room or file unavailable to the current member."},
    409: {"description": "Conflicting command or file version."},
    422: {"description": "Invalid input or file blocked by the current content policy."},
    503: {"description": "The content policy or storage provider is unavailable."},
}


def _policy(permission: str) -> ResourcePolicy:
    return RES("room", permission, param="room_id", min_visible="can_view")


def _filename_header(value: str) -> str:
    if len(value) > 1500 or not value.isascii() or re.search(r"%(?![a-fA-F0-9]{2})", value):
        raise AppError("ROOM_FILE_NAME_INVALID", "파일 이름을 확인해 주세요.", 422)
    try:
        return unquote_to_bytes(value).decode("utf-8")
    except UnicodeDecodeError as error:
        raise AppError("ROOM_FILE_NAME_INVALID", "파일 이름을 확인해 주세요.", 422) from error


def _download(value: InspectedRoomFile, *, attachment: bool) -> Response:
    mode = "attachment" if attachment else "inline"
    return Response(
        value.content,
        media_type=value.media_type,
        headers={
            "Cache-Control": NO_STORE,
            "Content-Disposition": f"{mode}; filename*=UTF-8''{quote(value.filename, safe='')}",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("")
@authz_policy(_policy("can_view"))
async def list_approved(
    room_id: UUID, response: Response, db: DB, context: Context, authz: Authz
) -> RoomPublishedFilePage:
    response.headers["Cache-Control"] = NO_STORE
    return RoomPublishedFilePage(
        items=await files.list_files(db, context, room_id=room_id, authz=authz)
    )


@router.post(
    "",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": FILE_BYTES,
            "description": f"UTF-8 file bytes, up to {MAX_ROOM_FILE_BYTES} bytes.",
        }
    },
    responses={
        **PUBLICATION_RESPONSES,
        413: {"description": "File exceeds the byte limit."},
        415: {"description": "Unsupported media type or character encoding."},
    },
)
@authz_policy(_policy("can_edit_room"))
async def register(
    room_id: UUID,
    request: Request,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    csrf: CSRF,
    command_id: CommandId,
    filename_header: Annotated[
        str, Header(alias="X-Room-Filename", description="Percent-encoded UTF-8 .txt or .md name.")
    ],
    file_id: Annotated[UUID | None, Header(alias="X-Room-File-Id")] = None,
    expected_version: Annotated[int | None, Header(ge=1, alias="X-Expected-Version")] = None,
) -> RoomPublishedFileView:
    _, received_member_period_id = await access_file_room(
        db, context, room_id, "can_edit_room", authz=authz
    )
    # Release the database connection while the client streams its body.
    await db.commit()
    if (file_id is None) != (expected_version is None):
        raise AppError(
            "ROOM_FILE_VERSION_REQUIRED", "변경할 파일과 버전을 함께 선택해 주세요.", 422
        )
    name = _filename_header(filename_header)
    content_type = request.headers.get("content-type", "").lower().strip()
    media, *options = map(str.strip, content_type.split(";"))
    if media not in FILE_MEDIA or any(
        p not in ("charset=utf-8", 'charset="utf-8"') for p in options
    ):
        raise AppError("ROOM_FILE_FORMAT_UNSUPPORTED", "지원하지 않는 파일 형식입니다.", 415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_ROOM_FILE_BYTES:
            raise AppError("ROOM_FILE_TOO_LARGE", "파일 크기 제한을 초과했습니다.", 413)
        data.extend(chunk)
    item, created = await files.register_file(
        db,
        context,
        room_id=room_id,
        command_id=command_id,
        filename=name,
        media_type=media,
        content=bytes(data),
        file_id=file_id,
        expected_version=expected_version,
        received_member_period_id=received_member_period_id,
        authz=authz,
    )
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = NO_STORE
    return item


@router.get("/candidates")
@authz_policy(_policy("can_view"))
async def list_candidates(
    room_id: UUID,
    assignment_id: UUID,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    exact_attempt: bool = False,
) -> RoomFilePage:
    response.headers["Cache-Control"] = NO_STORE
    return RoomFilePage(
        items=await candidates.list_candidates(
            db,
            context,
            room_id=room_id,
            assignment_id=assignment_id,
            authz=authz,
            exact_attempt=exact_attempt,
        )
    )


@router.get("/candidates/{version_id}/preview", response_class=Response, responses=READ_RESPONSES)
@authz_policy(_policy("can_view"))
async def preview_candidate(
    room_id: UUID, version_id: UUID, db: DB, context: Context, authz: Authz
) -> Response:
    return _download(
        await candidates.candidate_content(
            db, context, room_id=room_id, version_id=version_id, authz=authz
        ),
        attachment=False,
    )


@router.post("/candidates/{version_id}/publish", status_code=201, responses=PUBLICATION_RESPONSES)
@authz_policy(_policy("can_post"))
async def publish(
    room_id: UUID,
    version_id: UUID,
    body: PublishRoomFile,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    csrf: CSRF,
) -> RoomPublishedFileView:
    item, created = await files.publish_candidate(
        db,
        context,
        room_id=room_id,
        candidate_id=version_id,
        command_id=body.client_request_id,
        expected_sha256=body.sha256,
        authz=authz,
    )
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = NO_STORE
    return item


@router.get("/{version_id}/preview", response_class=Response, responses=READ_RESPONSES)
@authz_policy(_policy("can_view"))
async def preview(
    room_id: UUID, version_id: UUID, db: DB, context: Context, authz: Authz
) -> Response:
    return _download(
        await files.file_content(db, context, room_id=room_id, version_id=version_id, authz=authz),
        attachment=False,
    )


@router.post(
    "/{version_id}/rename",
    status_code=201,
    responses={
        **PUBLICATION_RESPONSES,
        200: {"model": RoomPublishedFileView, "description": "Previously renamed file version."},
    },
)
@authz_policy(_policy("can_edit_room"))
async def rename(
    room_id: UUID,
    version_id: UUID,
    body: RenameRoomFile,
    response: Response,
    db: DB,
    context: Context,
    authz: Authz,
    csrf: CSRF,
) -> RoomPublishedFileView:
    item, created = await rename_file(
        db, context, room_id=room_id, version_id=version_id, body=body, authz=authz
    )
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = NO_STORE
    return item


@router.get("/{version_id}/download", response_class=Response, responses=READ_RESPONSES)
@authz_policy(_policy("can_view"))
async def download(
    room_id: UUID, version_id: UUID, db: DB, context: Context, authz: Authz
) -> Response:
    return _download(
        await files.file_content(db, context, room_id=room_id, version_id=version_id, authz=authz),
        attachment=True,
    )


@router.delete("/{version_id}", status_code=204, response_class=Response)
@authz_policy(_policy("can_revoke"))
async def revoke(
    room_id: UUID,
    version_id: UUID,
    command_id: CommandId,
    db: DB,
    context: Context,
    authz: Authz,
    csrf: CSRF,
) -> Response:
    await files.revoke_file(
        db, context, room_id=room_id, version_id=version_id, command_id=command_id, authz=authz
    )
    return Response(status_code=204, headers={"Cache-Control": NO_STORE})
