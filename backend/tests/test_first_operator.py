import pytest
from sqlalchemy import select

from app.auth.password import verify_password
from app.exceptions import ConflictError
from app.models.organization import OrganizationMember, OrganizationRoleGrant, TenantRoleGrant
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.seed.first_operator import create_first_operator
from tests.authz.registration_fixture import seed_registration_default
from tests.sqlite_test_engine import TestSession


async def test_first_operator_is_created_with_default_memberships_and_only_once():
    account = RegisterRequest(
        email="operator@example.com",
        display_name="첫 운영자",
        name=None,
        password="test-only-password",
    )
    async with TestSession() as db:
        default = await seed_registration_default(db)
        async with db.begin():
            user = await create_first_operator(db, account)
        assert user.is_super_user and user.is_active
        assert user.email_verified_at is None
        assert verify_password(account.password, user.hashed_password)
        assert user.last_active_org_id == default.id
        assert await db.get(OrganizationMember, (default.id, user.id)) is not None
        assert await db.scalar(select(TenantRoleGrant.role)) == "admin"
        assert await db.scalar(select(OrganizationRoleGrant.role)) == "admin"
        with pytest.raises(ConflictError, match="이미 플랫폼 운영자"):
            await create_first_operator(
                db, account.model_copy(update={"email": "other@example.com"})
            )
        assert list(await db.scalars(select(User.email))) == [account.email]
