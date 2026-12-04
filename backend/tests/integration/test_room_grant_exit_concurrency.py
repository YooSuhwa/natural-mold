"""An organization exit and a room share serialize on their shared parent."""

import asyncio
from collections.abc import Iterator
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.grant_validation import GrantRequest, GrantTarget
from app.authz.grants import GrantService
from app.authz.org_context import OrgContext
from app.authz.org_control import OrgControlContext, OrgControlTarget, load_org_write_control
from app.authz.service import AuthzService
from app.config import settings
from app.database import tenant_session
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.organization import OrganizationMember
from app.models.room import Room, RoomMemberPeriod
from app.services.orgs.info import OrgMutationRequest
from app.services.orgs.members import MemberMutationRequest, remove_member
from app.services.orgs.versioning import etag
from tests.authz.d04_support import Unavailable
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.tenant_member_exit_native_fixture import NativeCompany, audit_request, seed_company

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as database:
        yield database


async def _seed(lab: RlsLab) -> tuple[NativeCompany, OrgContext, UUID]:
    engine = create_async_engine(async_url(lab.admin_url))
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            company = await seed_company(db, org_count=1)
            context = OrgContext(company.organizations[0], company.tenant_id, company.actor.id)
            room = Room(tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.user_id)
            db.add_all(
                [
                    OrganizationMember(
                        tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.user_id
                    ),
                    room,
                ]
            )
            await db.commit()
            return company, context, room.id
    finally:
        await engine.dispose()


async def _grant(
    db: AsyncSession, authz: AuthzService, context: OrgContext, room_id: UUID, target: UUID
) -> None:
    change = await GrantService(authz=authz).grant(
        db, context, GrantTarget("room", room_id), GrantRequest("member", "user", target)
    )
    assert change.outbox_ids


async def _exit(
    db: AsyncSession, authz: AuthzService, company: NativeCompany, control: OrgControlContext
) -> None:
    mutation = OrgMutationRequest(db, audit_request(), etag(control.organization.updated_at))
    await remove_member(MemberMutationRequest(mutation, company.target_id), control, authz)


async def _wait_for_block(holder: AsyncSession, waiter_pid: int, task: asyncio.Task[None]) -> None:
    while not await holder.scalar(
        text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": waiter_pid}
    ):
        if task.done():
            await task
            pytest.fail("Competing room share and organization exit did not serialize")
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("exit_first", [True, False], ids=["exit-first", "grant-first"])
async def test_org_exit_and_room_grant_serialize(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch, exit_first: bool
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    # Both transactions finish before the OpenFGA worker acknowledges any projected share.
    authz = await bind_request_authz(AuthzService(Unavailable(), mode="enforce"))
    company, context, room_id = await _seed(lab)
    engine = create_async_engine(async_url(lab.app_url))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    target = OrgControlTarget(context.org_id, "can_manage_members")

    async def lock_exit(db: AsyncSession) -> OrgControlContext:
        return await load_org_write_control(db, company.actor, target, context.tenant_id)

    try:
        async with (
            tenant_session(context, maker=sessions) as holder,
            tenant_session(context, maker=sessions) as waiter,
        ):
            waiter_pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(waiter_pid, int)
            if exit_first:
                control = await lock_exit(holder)
                pending = asyncio.create_task(
                    _grant(waiter, authz, context, room_id, company.target_id)
                )
            else:
                await _grant(holder, authz, context, room_id, company.target_id)

                async def competing_exit() -> None:
                    await _exit(waiter, authz, company, await lock_exit(waiter))

                pending = asyncio.create_task(competing_exit())
            try:
                async with asyncio.timeout(15):
                    await _wait_for_block(holder, waiter_pid, pending)
                    if exit_first:
                        await _exit(holder, authz, company, control)
                        with pytest.raises(AppError) as denied:
                            await pending
                        assert (denied.value.code, denied.value.details) == (
                            "grant_invalid",
                            {"reason": "principal"},
                        )
                        await waiter.rollback()
                    else:
                        await holder.commit()
                        await pending
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

        async with tenant_session(context, maker=sessions) as db:
            member = await db.get(OrganizationMember, (context.org_id, company.target_id))
            assert member is not None and member.status == "removed"
            grants = list(
                await db.scalars(
                    select(ResourceGrant).where(
                        ResourceGrant.resource_type == "room",
                        ResourceGrant.resource_id == room_id,
                        ResourceGrant.principal_id == company.target_id,
                    )
                )
            )
            periods = list(
                await db.scalars(
                    select(RoomMemberPeriod).where(
                        RoomMemberPeriod.room_id == room_id,
                        RoomMemberPeriod.user_id == company.target_id,
                    )
                )
            )
            assert not periods
            if exit_first:
                assert not grants
            else:
                [revoked] = grants
                assert revoked.state in ("revoking", "revoked")
    finally:
        await engine.dispose()
