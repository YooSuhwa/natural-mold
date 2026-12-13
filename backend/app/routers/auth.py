"""/api/auth endpoints — register, login, logout, refresh, me.

ADR-016 §5. The router itself stays thin: parse → service call →
attach cookies → return body. Rate limits come from the shared
``app.state.limiter`` (slowapi).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cookies import clear_auth_cookies, set_active_org_cookie, set_auth_cookies
from app.auth.sso.link_pending import clear_link_cookie, pending_link_method
from app.auth.sso.logout import provider_logout_url
from app.auth.sso.session_gate import login_gate
from app.authz.membership_apply import apply_for_request
from app.authz.policies import PUBLIC, SELF, authz_policy
from app.config import settings
from app.database import bind_platform
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_identity_db,
    verify_csrf,
)
from app.exceptions import AppError
from app.rate_limit import limiter
from app.schemas.auth import (
    AuthResponse,
    ConfirmSignupRequest,
    LoginRequest,
    LogoutResponse,
    ProfileUpdateRequest,
    RefreshResponse,
    RegisterRequest,
    SignupChallengeRequest,
    SignupChallengeResponse,
    UserResponse,
)
from app.services import (
    account_signup,
    audit_service,
    auth_service,
    user_profile_service,
    user_service,
)
from app.services.registration_personal import fan_out_personal_catalog
from app.services.registration_service import Registration
from app.services.sso.discovery import refuse_sso_domain_signup

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"], dependencies=[Depends(get_identity_db)])
signup_router = APIRouter(prefix="/api/auth/register", tags=["auth"])


@signup_router.post("", response_model=AuthResponse | SignupChallengeResponse, status_code=202)
@authz_policy(PUBLIC)
@limiter.limit("5/hour")
async def register_endpoint(
    request: Request,
    response: Response,
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse | SignupChallengeResponse:
    if settings.app_env == "production" or settings.account_mail_signup_enabled:
        await bind_platform(db, "auth.email_signup")
        return await account_signup.start(db, payload, request)

    await get_identity_db(db)
    await refuse_sso_domain_signup(db, payload.email)
    registration = await auth_service.register(db, payload, request)
    response.status_code = 201
    return await _finish_registration(request, response, db, registration)


@signup_router.post("/resend", response_model=SignupChallengeResponse, status_code=202)
@authz_policy(PUBLIC)
async def resend_signup(
    request: Request, payload: SignupChallengeRequest, db: AsyncSession = Depends(get_db)
) -> SignupChallengeResponse:
    await bind_platform(db, "auth.email_signup")
    return await account_signup.resend(db, payload.challenge_id, request)


@signup_router.post("/confirm", response_model=AuthResponse, status_code=201)
@authz_policy(PUBLIC)
async def confirm_signup(
    request: Request,
    response: Response,
    payload: ConfirmSignupRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    await bind_platform(db, "auth.email_signup")
    registration = await account_signup.confirm(
        db, payload.challenge_id, payload.code.get_secret_value(), request
    )
    return await _finish_registration(request, response, db, registration)


async def _finish_registration(
    request: Request, response: Response, db: AsyncSession, registration: Registration
) -> AuthResponse:
    user = registration.user
    access, refresh, csrf = await auth_service.issue_tokens(db, user, request)
    await user_service.record_login_success(db, user, ip=auth_service.client_ip(request))
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.register",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
        metadata={
            "auto_login": True,
            "promoted_to_super_user": bool(user.is_super_user),
        },
    )
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.login",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
        metadata={"source": "register"},
    )
    await db.commit()
    if registration.personal_org_id is not None:
        await fan_out_personal_catalog(request, user.id, registration.personal_org_id)
    await apply_for_request(request, db)
    set_auth_cookies(
        response,
        access_token=access,
        refresh_token=refresh,
        csrf_token=csrf,
    )
    if user.last_active_org_id is not None:
        set_active_org_cookie(response, user.last_active_org_id)
    return AuthResponse(user=UserResponse.model_validate(user), csrf_token=csrf)


@router.post("/login", response_model=AuthResponse)
@authz_policy(PUBLIC)
@limiter.limit("10/minute")
async def login_endpoint(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Verify credentials, mint cookies, return user + CSRF body."""

    try:
        user = await auth_service.authenticate(db, email=payload.email, password=payload.password)
    except AppError as exc:
        await audit_service.record_event(
            db,
            actor_type="user",
            actor_email_snapshot=payload.email,
            action="auth.login",
            target_type="user",
            outcome="failure",
            reason_code=exc.code,
            reason_message=exc.message,
            request=request,
            metadata={"email": payload.email},
        )
        await db.commit()
        raise
    method, connection_id, fingerprint = await pending_link_method(db, request, user)
    await login_gate(db, user, request, method)
    access, refresh, csrf = await auth_service.issue_tokens(
        db, user, request, method, sso_connection_id=connection_id, oidc_config_hash=fingerprint
    )
    await user_service.record_login_success(db, user, ip=auth_service.client_ip(request))
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.login",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
    )
    await db.commit()
    await apply_for_request(request, db)
    clear_link_cookie(response)
    set_auth_cookies(
        response,
        access_token=access,
        refresh_token=refresh,
        csrf_token=csrf,
    )
    return AuthResponse(user=UserResponse.model_validate(user), csrf_token=csrf)


@router.post("/logout", response_model=LogoutResponse, response_model_exclude_none=True)
@authz_policy(SELF)
async def logout_endpoint(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> LogoutResponse:
    """End the authenticated login and its refresh chain.

    CSRF-checked so a malicious site can't log the user out via a
    cross-origin POST.
    """

    refresh = request.cookies.get(settings.cookie_name_refresh)
    await auth_service.end_login(
        db,
        _user.id,
        _user.session_version,
        _user.login_session_id,
        refresh,
        request.headers.get("X-Logout-Context"),
    )
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=_user.id,
        actor_email_snapshot=_user.email,
        owner_user_id=_user.id,
        owner_email_snapshot=_user.email,
        action="auth.logout",
        target_type="user",
        target_id=_user.id,
        target_name_snapshot=_user.email,
        outcome="success",
        request=request,
    )
    await db.commit()
    clear_auth_cookies(response)
    url = await provider_logout_url(db, _user.id, _user.login_session_id)
    return LogoutResponse(ok=True, idp_logout_url=url)


@router.post("/refresh", response_model=RefreshResponse)
@authz_policy(PUBLIC)
@limiter.limit("30/minute")
async def refresh_endpoint(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> RefreshResponse:
    """Rotate the refresh cookie. No CSRF — cookie alone authorizes."""

    refresh = request.cookies.get(settings.cookie_name_refresh)
    if not refresh:
        raise AppError(code="invalid_refresh", message="세션이 만료되었습니다", status=401)
    access, new_refresh, csrf, user = await auth_service.rotate_refresh(db, refresh, request)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.refresh",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
    )
    await db.commit()
    set_auth_cookies(
        response,
        access_token=access,
        refresh_token=new_refresh,
        csrf_token=csrf,
    )
    return RefreshResponse(csrf_token=csrf)


@router.get("/me", response_model=UserResponse)
@authz_policy(SELF)
async def me_endpoint(
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> UserResponse:
    """Return the authenticated user.

    Re-fetches the row so fields like ``last_login_at`` (not carried
    on ``CurrentUser``) reflect persisted state.
    """

    db_user = await user_service.get_by_id(db, user.id)
    if db_user is None:
        raise AppError(code="not_authenticated", message="인증이 필요합니다", status=401)
    response.headers["Cache-Control"] = "private, no-store"
    if user.login_session_id:
        response.headers["X-Logout-Context"] = auth_service.logout_context(user.login_session_id)
    return UserResponse.model_validate(db_user)


async def _load_profile_user(db: AsyncSession, user: CurrentUser):
    db_user = await user_service.get_by_id(db, user.id)
    if db_user is None:
        raise AppError(code="not_authenticated", message="인증이 필요합니다", status=401)
    return db_user


@router.patch("/me/profile", response_model=UserResponse)
@authz_policy(SELF)
async def update_profile_endpoint(
    request: Request,
    payload: ProfileUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> UserResponse:
    db_user = await _load_profile_user(db, user)
    changed_fields = sorted(payload.model_fields_set)
    user_profile_service.apply_profile_update(db_user, payload)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.profile_update",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
        metadata={"changed_fields": changed_fields},
    )
    await db.commit()
    await db.refresh(db_user)
    return UserResponse.model_validate(db_user)


@router.post("/me/avatar-image", response_model=UserResponse)
@authz_policy(SELF)
async def upload_avatar_image_endpoint(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> UserResponse:
    db_user = await _load_profile_user(db, user)
    await user_profile_service.save_avatar_image(db_user, file)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.avatar_upload",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
        metadata={"filename": file.filename, "content_type": file.content_type},
    )
    await db.commit()
    await db.refresh(db_user)
    return UserResponse.model_validate(db_user)


@router.delete("/me/avatar-image", response_model=UserResponse)
@authz_policy(SELF)
async def delete_avatar_image_endpoint(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> UserResponse:
    db_user = await _load_profile_user(db, user)
    await user_profile_service.delete_avatar_image(db_user)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=user.id,
        actor_email_snapshot=user.email,
        owner_user_id=user.id,
        owner_email_snapshot=user.email,
        action="auth.avatar_delete",
        target_type="user",
        target_id=user.id,
        target_name_snapshot=user.email,
        outcome="success",
        request=request,
    )
    await db.commit()
    await db.refresh(db_user)
    return UserResponse.model_validate(db_user)


@router.get("/me/avatar-image")
@authz_policy(SELF)
async def get_avatar_image_endpoint(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    db_user = await _load_profile_user(db, user)
    path = await user_profile_service.avatar_image_file(db_user)
    if path is None:
        await db.commit()
        return Response(status_code=204)
    return FileResponse(
        path,
        media_type="image/webp",
    )


__all__ = ["router"]
