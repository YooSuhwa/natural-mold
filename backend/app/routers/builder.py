"""Create and bind Builder sessions and serve their generated images."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import registration
from app.authz.org_context import OrgContext
from app.authz.policies import CAP, PRIVATE, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.error_codes import (
    image_not_found,
    session_not_found,
)
from app.schemas.builder import (
    BuilderAvatarUploadResponse,
    BuilderConversationResponse,
    BuilderRoomReturn,
    BuilderSessionResponse,
    BuilderStartRequest,
)
from app.services import agent_avatar_upload as avatar_upload
from app.services import builder_service
from app.services.builder_conversation import (
    bind_builder_conversation,
    builder_carrier_id,
)
from app.services.room_builder_return import builder_target

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/builder", tags=["builder"])


@router.post("", response_model=BuilderSessionResponse, status_code=201)
@authz_policy(CAP("cap_create_agent"))
async def start_build(
    data: BuilderStartRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
):
    """빌드 세션을 시작한다."""
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    await registration.admit(db, context, "agent")
    room_task_id = None
    if data.room_origin is not None:
        target = await builder_target(
            db, context, authz, data.room_origin.task_id, origin_room=data.room_origin.room_id
        )
        room_task_id = target.task_id
    return await builder_service.create_session(
        db,
        context,
        data.user_request,
        client_request_id=data.client_request_id,
        room_return_task_id=room_task_id,
    )


@router.get("/{session_id}", response_model=BuilderSessionResponse)
@authz_policy(PRIVATE("builder_sessions", param="session_id"))
async def get_build_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    """빌드 세션 상태를 조회한다."""
    session = await builder_service.get_session(db, session_id, context)
    if not session:
        raise session_not_found()
    return session


@router.get("/{session_id}/room-return", response_model=BuilderRoomReturn)
@authz_policy(PRIVATE("builder_sessions", param="session_id"))
async def room_return(
    session_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> BuilderRoomReturn:
    session = await builder_service.get_session(db, session_id, context)
    if session is None or session.room_return_task_id is None:
        raise session_not_found()
    response.headers["Cache-Control"] = "private, no-store"
    target = await builder_target(
        db, context, authz, session.room_return_task_id, agent_id=session.agent_id
    )
    if session.status == "completed" and session.agent_id is not None:
        target.confirmation_key = uuid.uuid5(session.id, "confirm-room-assignment")
        target.new_work_key = uuid.uuid5(session.id, "create-own-room-work")
    return target


@router.put("/{session_id}/conversation", response_model=BuilderConversationResponse)
@authz_policy(PRIVATE("builder_sessions", param="session_id"))
async def bind_build_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> BuilderConversationResponse:
    session = await bind_builder_conversation(db, session_id, context, authz)
    return BuilderConversationResponse.model_validate(
        {
            **BuilderSessionResponse.model_validate(session).model_dump(),
            "conversation_agent_id": builder_carrier_id(context),
        }
    )


@router.get("/{session_id}/image/{filename}")
@authz_policy(PRIVATE("builder_sessions", param="session_id"))
async def serve_builder_image(
    session_id: uuid.UUID,
    filename: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
):
    """Phase 6에서 생성한 임시 이미지 미리보기를 서빙한다.

    세션 소유자만 접근 가능 (다른 사용자의 builder 이미지 접근 차단).
    """
    from app.agent_runtime.builder_v3.image_gen import resolve_local_path

    session = await builder_service.get_session(db, session_id, context)
    if not session:
        raise session_not_found()

    path = resolve_local_path(str(session_id), filename)
    if not path:
        raise image_not_found()

    return FileResponse(path)


@router.put("/{session_id}/avatar", response_model=BuilderAvatarUploadResponse)
@authz_policy(PRIVATE("builder_sessions", param="session_id"))
async def upload_builder_avatar(
    session_id: uuid.UUID,
    response: Response,
    file: UploadFile = File(),
    card_id: uuid.UUID = Form(),
    proposal_revision: int = Form(ge=1, lt=2_147_483_647),
    appearance: str = Form(max_length=4096),
    capture_version: int = Form(ge=1, lt=2_147_483_647),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> BuilderAvatarUploadResponse:
    response.headers["Cache-Control"] = "private, no-store"
    avatar_upload.require_upload_enabled()
    session = await builder_service.get_session(db, session_id, context)
    if not session:
        raise session_not_found()
    outfit = avatar_upload.parse_builder_appearance(appearance)
    avatar_upload.require_capture_version(capture_version)
    contents = await avatar_upload.validated_png(file)
    upload_id = await avatar_upload.store_builder_avatar(
        session.id, card_id, proposal_revision, outfit, capture_version, contents
    )
    return BuilderAvatarUploadResponse(upload_id=upload_id, capture_version=capture_version)
