from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.policies import SELF, authz_policy
from app.database import bind_platform
from app.dependencies import CurrentUser, get_current_user, get_db, verify_csrf
from app.schemas.timestamp import UtcDatetime
from app.services import account_email_verification

router = APIRouter(prefix="/api/auth/me/email-verification", tags=["auth"])

Actor = Annotated[CurrentUser, Depends(get_current_user)]
Database = Annotated[AsyncSession, Depends(get_db)]
Csrf = Annotated[None, Depends(verify_csrf)]


class VerifyRequest(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=128)


class VerifyConfirm(BaseModel):
    code: SecretStr = Field(min_length=6, max_length=6)


class VerifyView(BaseModel):
    expires_at: UtcDatetime
    resend_after: UtcDatetime


@router.post("/request", response_model=VerifyView, status_code=202)
@authz_policy(SELF)
async def request_verification(
    request: Request, payload: VerifyRequest, actor: Actor, db: Database, _csrf: Csrf
) -> VerifyView:
    await bind_platform(db, "auth.verify_existing_email")
    expires, resend = await account_email_verification.request_code(
        db, actor, payload.password.get_secret_value(), request
    )
    return VerifyView(expires_at=expires, resend_after=resend)


@router.post("/confirm", status_code=204, response_class=Response)
@authz_policy(SELF)
async def confirm_verification(
    request: Request, payload: VerifyConfirm, actor: Actor, db: Database, _csrf: Csrf
) -> Response:
    await bind_platform(db, "auth.verify_existing_email")
    await account_email_verification.confirm_code(
        db, actor, payload.code.get_secret_value(), request
    )
    return Response(status_code=204)
