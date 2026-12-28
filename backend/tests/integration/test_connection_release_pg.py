"""A member exit releases connected credentials under real foreign keys, RLS and row locks."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.credential_binding_scope import drop_member_connections
from app.authz.member_exit_settlement import MemberExitSettlement
from app.authz.org_context import OrgContext
from app.authz.org_control import OrgControlContext
from app.authz.org_member_exit import apply_member_exit, preflight_member_exit
from app.authz.runtime import legacy_service
from app.config import settings
from app.database import tenant_session
from app.models.credential import Credential
from app.models.organization import Organization
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from app.schemas.org_member_exit import MemberRemoval
from tests.authz.e01_support import OTHER_USER_ID, THIRD_USER_ID, add_credential, add_tool
from tests.authz.e02_support import seed_admin
from tests.authz.e09_support import MEMBER
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_connection_release import connect
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait

pytestmark = pytest.mark.integration
CTX = unit_context(TEST_USER_ID)
LEAVER = OrgContext(TEST_ORG_ID, TEST_TENANT_ID, OTHER_USER_ID)


@pytest.fixture
async def maker(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        try:
            async with AsyncSession(admin, expire_on_commit=False) as owner:
                await seed_admin(owner)
            monkeypatch.setattr(settings, "db_rls_enabled", True)
            yield async_sessionmaker(app, expire_on_commit=False)
        finally:
            await app.dispose()
            await admin.dispose()


async def _connected(maker: async_sessionmaker[AsyncSession]) -> tuple[Credential, Tool]:
    """The leaver's account, connected to a colleague's tool and set on their own tool."""
    async with tenant_session(CTX, maker=maker) as db:
        account = await add_credential(db, owner=OTHER_USER_ID)
        own = await add_tool(db, owner=OTHER_USER_ID, name="own")
        own.credential_id = account.id
        await connect(db, account, OTHER_USER_ID, (await add_tool(db)).id)
        return account, own


async def test_an_exit_deletes_the_account_and_moves_the_tool_that_used_it(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    account, own = await _connected(maker)
    removal = MemberRemoval.model_validate(
        {
            "reason": "left",
            "resolutions": [
                {"resource_type": "credential", "resource_id": account.id, "action": "delete"},
                {
                    "resource_type": "tool",
                    "resource_id": own.id,
                    "new_owner_id": THIRD_USER_ID,
                },
            ],
        }
    )
    async with tenant_session(CTX, maker=maker) as db:
        organization = await db.get_one(Organization, TEST_ORG_ID)
        control = OrgControlContext(organization, MEMBER, ("can_manage_members",))
        settle = MemberExitSettlement(db, legacy_service(), control, OTHER_USER_ID, removal)
        plan = await preflight_member_exit(db, control, OTHER_USER_ID, settle=settle)
        await apply_member_exit(db, plan)
        await db.commit()
    async with tenant_session(CTX, maker=maker) as db:
        assert await db.get(Credential, account.id) is None
        moved = await db.get_one(Tool, own.id)
        assert (moved.user_id, moved.credential_id) == (THIRD_USER_ID, None)


async def test_an_exit_waits_for_a_credential_edit_before_touching_its_accounts(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    account, _ = await _connected(maker)
    async with (
        tenant_session(CTX, maker=maker) as editing,
        tenant_session(CTX, maker=maker) as leaving,
    ):
        await editing.scalar(select(Credential.id).filter_by(id=account.id).with_for_update())
        pid = await leaving.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(pid, int)
        cleanup = asyncio.create_task(drop_member_connections(leaving, LEAVER))
        await commit_after_lock_wait(editing, pid, cleanup)
        await leaving.commit()
        assert await leaving.scalar(select(ResourceCredentialBinding.id)) is None
