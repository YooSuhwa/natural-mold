"""Detached room runs revalidate membership continuity and independent agent rights."""

from collections.abc import AsyncIterator, Iterator
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.client import open_client
from app.authz.config import AuthzSettings
from app.authz.fake import FakeAuthz
from app.authz.principal import Principal
from app.authz.room_access import authorize_room
from app.authz.room_execution_scope import recheck_room_execution, room_context_for_run
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.config import settings
from app.database import SessionTenant, tenant_session
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.organization import OrganizationMember
from app.models.room import Room, RoomMemberPeriod
from app.models.room_work import RoomAssignment
from app.services.room_membership import reconcile_room_members
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.openfga_fixture import openfga_url as openfga_url
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration.test_room_membership_projection_recovery import live_config as live_config
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as database:
        yield database


async def _seed_execution(lab: RlsLab, agent_owner: UUID, identity_mode: str) -> ExecutionRows:
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with async_sessionmaker(admin, expire_on_commit=False)() as seed:
            rows = await seed_unit_room_execution(
                seed, agent_owner_id=agent_owner, identity_mode=identity_mode
            )
            if agent_owner != rows.actor.user_id:
                seed.add(
                    ResourceGrant(
                        tenant_id=rows.actor.tenant_id,
                        org_id=rows.actor.org_id,
                        resource_type="agent",
                        resource_id=rows.agent.id,
                        principal_type="user",
                        principal_id=rows.actor.user_id,
                        relation="consumer",
                    )
                )
            await seed.commit()
            return rows
    finally:
        await admin.dispose()


@pytest.fixture
async def app_sessions(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    engine = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_legacy_owner_rejoin_does_not_reauthorize_prior_physical_run(
    lab: RlsLab, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    owner = unit_context(TEST_USER_ID)
    authz = AuthzService(FakeAuthz(), mode="legacy")
    rows = await _seed_execution(lab, owner.user_id, "fixed")
    async with tenant_session(SessionTenant(lab.tenant_b), maker=app_sessions) as foreign:
        assert await foreign.get(RoomAssignment, rows.assignment.id) is None
    async with tenant_session(owner, maker=app_sessions) as worker:
        captured = await room_context_for_run(worker, rows.run.id, authz=authz)
        assert captured.member_period_id == rows.period.id
        assert captured.assignment_id == rows.assignment.id
        await worker.commit()

        async with tenant_session(owner, maker=app_sessions) as directory:
            room = await directory.get(Room, rows.room.id)
            member = await directory.get(OrganizationMember, (owner.org_id, owner.user_id))
            assert room is not None and member is not None
            member.status = "removed"
            await reconcile_room_members(directory, room, authz=authz)
            await directory.commit()
            member.status = "active"
            await reconcile_room_members(directory, room, authz=authz)
            await directory.commit()

        joined = await worker.scalar(
            select(RoomMemberPeriod.id).where(
                RoomMemberPeriod.room_id == rows.room.id,
                RoomMemberPeriod.user_id == owner.user_id,
                RoomMemberPeriod.ended_at.is_(None),
            )
        )
        assert joined is not None and joined != captured.member_period_id
        assert (await authorize_room(worker, owner, rows.room.id, authz=authz)).id == rows.room.id
        with pytest.raises(AppError) as recheck:
            await recheck_room_execution(worker, captured, authz=authz)
        assert recheck.value.status == 404
        with pytest.raises(AppError) as detached:
            await room_context_for_run(worker, rows.run.id, authz=authz)
        assert detached.value.status == 404


@pytest.mark.parametrize("identity_mode", ["fixed", "per_user"])
async def test_shared_agent_revocation_denies_existing_run_while_room_request_remains_live(
    lab: RlsLab,
    app_sessions: async_sessionmaker[AsyncSession],
    live_config: AuthzSettings,
    identity_mode: str,
) -> None:
    owner = unit_context(TEST_USER_ID)
    rows = await _seed_execution(lab, OTHER_USER_ID, identity_mode)
    org = f"organization:{owner.org_id}"
    requester = f"user:{owner.user_id}"
    room = f"room:{rows.room.id}"
    agent = f"agent:{rows.agent.id}"
    consumer = RelationTuple(requester, "consumer", agent)
    async with open_client(live_config) as fga, tenant_session(owner, maker=app_sessions) as worker:
        authz = AuthzService.from_settings(fga, live_config)
        await fga.write(
            [
                RelationTuple(requester, "member", org),
                RelationTuple(org, "org", room),
                RelationTuple(requester, "owner", room),
                RelationTuple(org, "org", agent),
                RelationTuple(f"user:{OTHER_USER_ID}", "owner", agent),
                consumer,
            ]
        )
        captured = await room_context_for_run(worker, rows.run.id, authz=authz)
        expected_subject = OTHER_USER_ID if identity_mode == "fixed" else owner.user_id
        assert captured.user_id == rows.run.user_id == owner.user_id
        assert rows.run.resource_owner_user_id == OTHER_USER_ID
        assert rows.run.on_behalf_of_user_id == expected_subject
        assert captured.credential_subject_user_id == rows.run.credential_subject_user_id
        assert captured.credential_subject_user_id == expected_subject
        await worker.commit()

        # The requester still owns the room and the agent still belongs to its roster.
        # Only the independent right to run the agent disappears at this boundary.
        await fga.delete([consumer])
        principal = Principal.for_user(owner)
        assert await authz.check(principal, "can_request", room, consistency="HIGHER_CONSISTENCY")
        assert not await authz.check(principal, "can_run", agent, consistency="HIGHER_CONSISTENCY")
        with pytest.raises(AppError) as denied:
            await recheck_room_execution(worker, captured, authz=authz)
        assert denied.value.status == 404
