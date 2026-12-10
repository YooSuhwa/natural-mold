"""Issue a recovery link after an operator independently verifies account ownership."""

import argparse
import asyncio
import re
import sys

from pydantic import EmailStr, TypeAdapter, ValidationError

from app.database import platform_session
from app.exceptions import AppError
from app.services.account_password_reset import issue_support_reset

_EMAIL = TypeAdapter(EmailStr)


async def _issue(operator: str, account: str, ticket: str) -> str:
    async with platform_session("auth.support_recovery") as db:
        return await issue_support_reset(
            db, operator_email=operator, account_email=account, ticket=ticket
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--ownership-verified", action="store_true", required=True)
    args = parser.parse_args()
    if not sys.stdout.isatty():
        parser.exit(2, "복구 링크를 표시하려면 비공개 터미널에서 실행해 주세요.\n")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args.ticket):
        parser.exit(2, "문의 번호는 영문, 숫자, 하이픈, 밑줄만 입력해 주세요.\n")
    try:
        operator = _EMAIL.validate_python(args.operator)
        account = _EMAIL.validate_python(args.account)
    except ValidationError:
        parser.exit(2, "운영자와 계정 이메일 형식을 확인해 주세요.\n")
    try:
        link = asyncio.run(_issue(operator, account, args.ticket))
    except AppError as error:
        parser.exit(1, f"{error.message}\n")
    print(link)


if __name__ == "__main__":
    main()
