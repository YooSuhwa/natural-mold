"""The signed-in user's settings in their active organization.

Runs on the identity scope like the other ``/api/me`` routes: the user's own row is written
there, and the company and organization rows it reads are part of the account directory.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.authz.org_context import OrgContext, resolve_org_context
from app.authz.policies import SELF, authz_policy
from app.dependencies import CurrentUser, get_current_user, get_identity_db, verify_csrf
from app.models.user import User
from app.schemas.execution_timezone import TimezoneChoice
from app.schemas.feature_settings import MySettings, MySettingsPatch
from app.services import feature_settings_admin

router = APIRouter(prefix="/api/me/settings", tags=["settings"])


async def _active_context(
    request: Request,
    db: AsyncSession = Depends(get_identity_db),
    user: CurrentUser = Depends(get_current_user),
) -> OrgContext:
    return await resolve_org_context(db, user, cookie=request.cookies.get(ACTIVE_ORG_COOKIE))


@router.get("", response_model=MySettings)
@authz_policy(SELF)
async def get_my_settings(
    db: AsyncSession = Depends(get_identity_db),
    context: OrgContext = Depends(_active_context),
) -> MySettings:
    return await feature_settings_admin.my_settings(db, context)


@router.patch("", response_model=MySettings, dependencies=[Depends(verify_csrf)])
@authz_policy(SELF)
async def patch_my_settings(
    payload: MySettingsPatch,
    db: AsyncSession = Depends(get_identity_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(_active_context),
) -> MySettings:
    return await feature_settings_admin.update_my_settings(db, user, context, payload.values)


timezone_router = APIRouter(prefix="/api/me/execution-timezone", tags=["settings"])


@timezone_router.get("")
@authz_policy(SELF)
async def read_my_timezone(
    db: AsyncSession = Depends(get_identity_db), context: OrgContext = Depends(_active_context)
) -> TimezoneChoice:
    user = await db.get_one(User, context.user_id)
    return TimezoneChoice.model_validate(
        {"timezone": (user.preferences or {}).get("execution_timezone")}
    )


@timezone_router.put("", dependencies=[Depends(verify_csrf)])
@authz_policy(SELF)
async def save_my_timezone(
    payload: TimezoneChoice,
    db: AsyncSession = Depends(get_identity_db),
    context: OrgContext = Depends(_active_context),
) -> TimezoneChoice:
    user = await db.get_one(User, context.user_id, with_for_update=True, populate_existing=True)
    prefs = dict(user.preferences or {})
    if payload.timezone is None:
        prefs.pop("execution_timezone", None)
    else:
        prefs["execution_timezone"] = payload.timezone
    user.preferences = prefs
    await db.commit()
    return payload
