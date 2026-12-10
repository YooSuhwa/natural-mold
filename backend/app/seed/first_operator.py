"""Provision the first platform operator from a deployment shell."""

import argparse
import asyncio
from getpass import getpass

from anyio.to_thread import run_sync
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.password import hash_password
from app.authz.registration_queries import locked_default_organization
from app.database import platform_session
from app.exceptions import AppError, ConflictError
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.services import audit_service, user_service
from app.services.registration_membership import DefaultEnrollment, enroll_default_organization


async def create_first_operator(db: AsyncSession, account: RegisterRequest) -> User:
    scope = await locked_default_organization(db)
    if await db.scalar(select(User.id).where(User.is_super_user.is_(True)).limit(1)):
        raise ConflictError("operator_exists", "이미 플랫폼 운영자 계정이 있습니다.")
    if await user_service.email_exists(db, account.email):
        raise ConflictError("email_already_exists", "이미 등록된 이메일입니다.")

    user = await user_service.create_user(
        db,
        email=account.email,
        password_hash=await run_sync(hash_password, account.password),
        name=account.profile_display_name,
        display_name=account.profile_display_name,
        is_super_user=True,
    )
    await enroll_default_organization(db, DefaultEnrollment(scope, user, bootstrap=True), None)
    await audit_service.record_event(
        db,
        actor_type="system",
        action="auth.operator_bootstrap",
        target_type="user",
        target_id=user.id,
        outcome="success",
    )
    return user


async def _provision(account: RegisterRequest) -> None:
    async with platform_session("auth.first_operator") as db, db.begin():
        await create_first_operator(db, account)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    password = getpass("운영자 비밀번호: ")
    if password != getpass("비밀번호 확인: "):
        parser.exit(2, "두 비밀번호가 일치하지 않습니다.\n")
    try:
        account = RegisterRequest(
            email=args.email, display_name=args.name, name=None, password=password
        )
    except ValidationError:
        parser.exit(2, "이메일, 표시 이름, 비밀번호 형식을 확인해 주세요.\n")
    try:
        asyncio.run(_provision(account))
    except AppError as error:
        parser.exit(1, f"{error.message}\n")
    print("첫 플랫폼 운영자 계정을 만들었습니다.")


if __name__ == "__main__":
    main()
