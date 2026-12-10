from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.policies import PUBLIC, authz_policy
from app.database import bind_platform
from app.dependencies import get_db
from app.rate_limit import limiter
from app.services import account_password_reset

router = APIRouter(prefix="/api/auth/password-reset", tags=["auth"])


class ResetRequest(BaseModel):
    email: EmailStr


class ResetConfirm(BaseModel):
    token: SecretStr = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=8, max_length=128)


@router.post("/request", status_code=202, response_class=Response)
@authz_policy(PUBLIC)
@limiter.limit("20/hour")
async def request_password_reset(
    request: Request, payload: ResetRequest, db: AsyncSession = Depends(get_db)
) -> Response:
    await bind_platform(db, "auth.password_reset")
    await account_password_reset.request_reset(db, payload.email, request)
    return Response(status_code=202)


@router.post("/confirm", status_code=204, response_class=Response)
@authz_policy(PUBLIC)
@limiter.limit("20/hour")
async def confirm_password_reset(
    request: Request, payload: ResetConfirm, db: AsyncSession = Depends(get_db)
) -> Response:
    await bind_platform(db, "auth.password_reset")
    await account_password_reset.confirm_reset(
        db, payload.token.get_secret_value(), payload.password.get_secret_value(), request
    )
    return Response(status_code=204)
