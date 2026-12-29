"""The expiry reminder reaches the current maintainers and preserves key privacy."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import expiry_notices
from app.credentials.boundary import has_expired
from app.credentials.service import OAUTH_DEFINITIONS, key_expiry
from app.exceptions import AppError
from app.models.notification import Notification
from app.models.user import User
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.e01_support import add_credential, seed
from tests.authz.e07_support import credential
from tests.authz.e09_support import make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID


@pytest.fixture(autouse=True)
async def _seed(db: AsyncSession) -> None:
    await seed(db)


async def test_reminder_rechecks_date_and_ownership_without_reopening_read_row(
    db: AsyncSession,
) -> None:
    today = datetime.now(UTC).date()
    saved = await add_credential(db)
    end = today + timedelta(days=31)
    saved.expires_on = end
    await db.commit()
    await expiry_notices.remind(db, today=today)
    assert await db.scalar(select(Notification).where(Notification.target_id == saved.id)) is None
    await expiry_notices.remind(db, today=today + timedelta(days=1))
    query = select(Notification).where(Notification.target_id == saved.id)
    row = (await db.scalars(query)).one()
    assert row.user_id == TEST_USER_ID and row.link == "/credentials"
    assert row.payload == {"target_name": saved.name, "expires_on": end.isoformat()}
    ctx = unit_context(TEST_USER_ID)
    assert await expiry_notices.visible(db, ctx, row)
    assert not await expiry_notices.visible(db, unit_context(OTHER_USER_ID), row)
    row.read_at = datetime.now(UTC)
    await db.commit()
    await expiry_notices.remind(db, today=today + timedelta(days=2))
    assert (await db.scalars(query)).one().read_at is not None
    saved.expires_on = None
    await db.flush()
    assert not await expiry_notices.visible(db, ctx, row)
    saved.expires_on = today
    await db.flush()
    await expiry_notices.remind(db, today=today)
    replacement = (await db.scalars(query.where(Notification.read_at.is_(None)))).one()
    assert replacement.payload["expires_on"] == today.isoformat()
    saved.user_id = OTHER_USER_ID
    await db.flush()
    assert not await expiry_notices.visible(db, ctx, replacement)


async def test_admin_and_operator_receive_only_their_own_management_notice(
    db: AsyncSession,
) -> None:
    await make_admin(db, OTHER_USER_ID)
    operator = await db.get_one(User, TEST_USER_ID)
    operator.is_super_user = True
    company = await credential(db, tenant_id=TEST_TENANT_ID, key="tenant-fixture")
    platform = await credential(db, tenant_id=None, key="platform-fixture")
    company.expires_on = platform.expires_on = datetime.now(UTC).date()
    await db.commit()
    await expiry_notices.remind(db)

    def query(target):
        return select(Notification).where(Notification.target_id == target.id)

    admin_row = (await db.scalars(query(company))).one()
    operator_row = (await db.scalars(query(platform))).one()
    assert admin_row.user_id == OTHER_USER_ID and admin_row.org_id is None
    assert operator_row.user_id == TEST_USER_ID and operator_row.org_id is not None
    assert await expiry_notices.visible(db, unit_context(TEST_USER_ID), operator_row)
    operator.is_super_user = False
    await db.flush()
    assert not await expiry_notices.visible(db, unit_context(TEST_USER_ID), operator_row)


@pytest.mark.parametrize("definition", sorted(OAUTH_DEFINITIONS))
async def test_refreshable_oauth_does_not_inherit_manual_expiry(
    db: AsyncSession, definition: str
) -> None:
    saved = await add_credential(db, definition_key=definition)
    today = datetime.now(UTC).date()
    assert key_expiry(definition, None) is None
    with pytest.raises(AppError):
        key_expiry(definition, today)
    saved.expires_on = today
    assert not has_expired(saved, today=today + timedelta(days=10))
    await db.flush()
    await expiry_notices.remind(db, today=today)
    assert await db.scalar(select(Notification).where(Notification.target_id == saved.id)) is None
