from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.policies import SUPER, authz_policy
from app.dependencies import CurrentUser, get_db, require_platform_operator, verify_csrf
from app.exceptions import ExternalServiceError
from app.schemas.account_mail import AccountMailView, ConfirmCandidate, SaveCandidate
from app.services import account_mail, account_mail_delivery, audit_service

router = APIRouter(prefix="/api/system/account-mail", tags=["account-mail"])

Operator = Annotated[CurrentUser, Depends(require_platform_operator)]
Database = Annotated[AsyncSession, Depends(get_db)]
Csrf = Annotated[None, Depends(verify_csrf)]


async def _audit(
    db: AsyncSession, actor: CurrentUser, request: Request, action: str, outcome: str = "success"
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=actor.id,
        owner_user_id=actor.id,
        request=request,
        target_type="account_mail_setting",
        target_id="platform",
        action=f"account_mail.{action}",
        outcome=outcome,
    )


@router.get("", response_model=AccountMailView)
@authz_policy(SUPER)
async def read_setting(db: Database, _operator: Operator) -> AccountMailView:
    return await account_mail.read_setting(db)


@router.put("/candidate", response_model=AccountMailView)
@authz_policy(SUPER)
async def save_candidate(
    payload: SaveCandidate, db: Database, operator: Operator, request: Request, _csrf: Csrf
) -> AccountMailView:
    row = await account_mail.locked_setting(db)
    account_mail.set_candidate(
        row, sender=payload.sender, api_key=payload.api_key.get_secret_value()
    )
    await _audit(db, operator, request, "save")
    await db.commit()
    return account_mail.setting_view(row)


@router.post("/test", response_model=AccountMailView)
@authz_policy(SUPER)
async def send_test(
    db: Database, operator: Operator, request: Request, _csrf: Csrf
) -> AccountMailView:
    row = await account_mail.locked_setting(db)
    mail, sender, api_key, digest = account_mail.prepare_test(row)
    await db.commit()
    failure = None
    try:
        await account_mail_delivery.deliver(mail, sender=sender, api_key=api_key)
    except ExternalServiceError as error:
        failure = error

    row = await account_mail.locked_setting(db)
    await db.refresh(row)
    if row.test_digest == digest:
        row.test_state = "failed" if failure else "accepted"
        if failure:
            row.test_digest = None
    await _audit(db, operator, request, "test", "failure" if failure else "success")
    await db.commit()
    if failure:
        raise failure
    return account_mail.setting_view(row)


@router.post("/activate", response_model=AccountMailView)
@authz_policy(SUPER)
async def activate_candidate(
    payload: ConfirmCandidate, db: Database, operator: Operator, request: Request, _csrf: Csrf
) -> AccountMailView:
    row = await account_mail.locked_setting(db)
    account_mail.activate(row, payload.receipt.get_secret_value())
    await _audit(db, operator, request, "activate")
    await db.commit()
    return account_mail.setting_view(row)


@router.delete("", response_model=AccountMailView)
@authz_policy(SUPER)
async def disable(
    db: Database, operator: Operator, request: Request, _csrf: Csrf
) -> AccountMailView:
    row = await account_mail.locked_setting(db)
    row.active = row.active_from = row.active_key_id = None
    account_mail.clear_candidate(row, "disabled")
    await _audit(db, operator, request, "disable")
    await db.commit()
    return account_mail.setting_view(row)
