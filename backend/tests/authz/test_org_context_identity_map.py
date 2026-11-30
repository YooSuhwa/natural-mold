"""An ORM identity-map cache is not an authority receipt for organization status."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import resolve_org_context
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.exceptions import AppError
from app.models.organization import Tenant
from app.models.user import User
from tests.conftest import TestSession

if TYPE_CHECKING:
    from tests.authz.org_context_fixture import OrgFixture

pytest_plugins = ["tests.authz.org_context_fixture"]


async def test_context_reloads_company_status_when_identity_map_is_stale(
    db: AsyncSession, org_fixture: OrgFixture
) -> None:
    # Given: the session has cached a company whose database status has changed.
    cached = await db.get(Tenant, org_fixture.tenant)
    assert cached is not None and cached.status == "active"
    await db.execute(
        update(Tenant)
        .where(Tenant.id == cached.id)
        .values(status="suspended")
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    assert cached.status == "active"
    # When: authority is resolved again in that same session.
    with pytest.raises(AppError) as captured:
        await resolve_org_context(db, org_fixture.user, cookie=str(org_fixture.first))
    # Then: database suspension wins over the cached active model.
    assert captured.value.code == "tenant_suspended"
    assert cached.status == "suspended"


async def test_private_actor_reads_user_and_membership_in_one_statement(
    db: AsyncSession, org_fixture: OrgFixture
) -> None:
    actor = PrivateResourceActor(org_fixture.user.id, org_fixture.first, org_fixture.tenant)
    reads = Mock(return_value=None)
    event.listen(db.sync_session, "do_orm_execute", reads)
    try:
        context = await resolve_private_actor(db, actor)
    finally:
        event.remove(db.sync_session, "do_orm_execute", reads)
    assert (context.user_id, context.org_id, context.tenant_id) == (
        actor.user_id,
        actor.org_id,
        actor.tenant_id,
    )
    assert reads.call_count == 1


@pytest.mark.parametrize("private", [False, True])
async def test_uncached_authority_never_transfers_model_payloads(
    org_fixture: OrgFixture, private: bool
) -> None:
    async with TestSession() as session:
        received = Mock(return_value=None)
        event.listen(session.get_bind(), "before_cursor_execute", received)
        try:
            if private:
                await resolve_private_actor(
                    session,
                    PrivateResourceActor(
                        org_fixture.user.id, org_fixture.first, org_fixture.tenant
                    ),
                )
            else:
                await resolve_org_context(session, org_fixture.user, cookie=str(org_fixture.first))
        finally:
            event.remove(session.get_bind(), "before_cursor_execute", received)
    sql = received.call_args.args[2].lower()
    assert received.call_count == 1
    assert not any(column in sql for column in ("hashed_password", "settings", "data_keys"))


async def test_private_actor_refreshes_a_held_user_and_reads_demotion(
    db: AsyncSession, org_fixture: OrgFixture
) -> None:
    user = await db.get(User, org_fixture.user.id)
    assert user is not None
    user.is_super_user = True
    await db.commit()
    await db.execute(
        update(User)
        .where(User.id == user.id)
        .values(is_super_user=False, name="New name")
        .execution_options(synchronize_session=False)
    )
    assert user.is_super_user
    context = await resolve_private_actor(
        db, PrivateResourceActor(user.id, org_fixture.first, org_fixture.tenant)
    )
    assert not context.is_super_user
    assert not user.is_super_user
    assert user.name == "New name"
