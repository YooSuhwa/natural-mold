"""Room membership periods follow organization and company lifecycle transactions."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.client import CheckQuery, Consistency
from app.authz.outbox import process_outbox
from app.authz.resource_lifecycle import on_resource_created
from app.authz.room_membership_drain import drain_room_memberships
from app.authz.service import AuthzService
from app.database import platform_sessions
from app.models.organization import Organization, OrganizationMember
from app.models.room import Room, RoomMemberPeriod
from app.services.orgs.versioning import etag
from app.services.room_membership import reconcile_room_members
from tests.conftest import TestSession
from tests.rooms.member_period_fixture import Projection

if TYPE_CHECKING:
    from tests.authz.platform_tenant_lifecycle_app import LifecycleCase

pytest_plugins = ["tests.authz.platform_tenant_lifecycle_app"]
WORKER_SESSIONS = platform_sessions("authz.outbox_drain", maker=TestSession)


class OwnerProjection(Projection):
    def verdict(self, query: CheckQuery, consistency: Consistency) -> bool:
        return (
            super().verdict(query, consistency)
            and (query.user, "owner", query.object) in self.tuples
        )


def _owner_authz(monkeypatch: pytest.MonkeyPatch, user_id: UUID) -> AuthzService:
    service = AuthzService(OwnerProjection(visible={f"user:{user_id}"}), mode="enforce")
    monkeypatch.setattr(runtime, "_current", service)
    return service


async def _owner_room(
    db: AsyncSession, case: LifecycleCase, org_id: UUID, authz: AuthzService
) -> tuple[UUID, UUID]:
    room = Room(tenant_id=case.tenant_id, org_id=org_id, user_id=case.member_id)
    db.add(room)
    await db.flush()
    await reconcile_room_members(db, room, authz=authz)
    change = await on_resource_created(db, room, mode=authz.mode)
    await db.commit()
    assert await _periods(db, room.id) == []
    assert authz.tuple_writer is not None
    delivery = await process_outbox(WORKER_SESSIONS, authz.tuple_writer)
    assert change.outbox_ids and set(change.outbox_ids) <= set(delivery.processed)
    assert await drain_room_memberships(WORKER_SESSIONS, authz) == 1
    [period] = await _periods(db, room.id)
    return room.id, period.id


async def _periods(db: AsyncSession, room_id: UUID) -> list[RoomMemberPeriod]:
    rows = await db.scalars(
        select(RoomMemberPeriod)
        .where(RoomMemberPeriod.room_id == room_id)
        .order_by(RoomMemberPeriod.joined_at)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def _assert_closed(db: AsyncSession, room_id: UUID, original_id: UUID) -> None:
    [closed] = await _periods(db, room_id)
    assert closed.id == original_id and closed.ended_at is not None


async def _assert_rejoined(
    db: AsyncSession, room_id: UUID, original_id: UUID, authz: AuthzService
) -> None:
    await _assert_closed(db, room_id, original_id)
    assert await db.scalar(select(Room.membership_check_at).where(Room.id == room_id)) is not None
    assert await drain_room_memberships(WORKER_SESSIONS, authz) == 1
    previous, current = await _periods(db, room_id)
    assert previous.id == original_id
    assert previous.ended_at is not None and previous.ended_at <= current.joined_at
    assert current.id != previous.id and current.ended_at is None


@pytest.mark.parametrize("schedule_deletion", [False, True])
async def test_company_loss_and_resume_records_distinct_periods_without_roster_access(
    db: AsyncSession,
    lifecycle_case: LifecycleCase,
    schedule_deletion: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = lifecycle_case
    authz = _owner_authz(monkeypatch, case.member_id)
    room_id, initial = await _owner_room(db, case, case.org_id, authz)
    if schedule_deletion:
        scheduled = await case.transition(
            "schedule-deletion", body={"confirm_slug": "moldy-default"}
        )
        assert scheduled.status_code == 200, scheduled.text
        await _assert_closed(db, room_id, initial)
        canceled = await case.transition("cancel-deletion")
        assert canceled.status_code == 200, canceled.text
    else:
        suspended = await case.transition("suspend")
        assert suspended.status_code == 200, suspended.text
    await _assert_closed(db, room_id, initial)
    resumed = await case.transition("resume")
    assert resumed.status_code == 200, resumed.text
    await _assert_rejoined(db, room_id, initial, authz)


async def test_archiving_an_organization_rotates_only_its_owners_period(
    db: AsyncSession, lifecycle_case: LifecycleCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = lifecycle_case
    authz = _owner_authz(monkeypatch, case.member_id)
    sibling_room, sibling_period = await _owner_room(db, case, case.org_id, authz)
    target = Organization(tenant_id=case.tenant_id, name="Archive target", slug="archive-target")
    db.add(target)
    await db.flush()
    db.add(OrganizationMember(tenant_id=case.tenant_id, org_id=target.id, user_id=case.member_id))
    room_id, initial = await _owner_room(db, case, target.id, authz)
    path = f"/api/tenants/{case.tenant_id}/organizations/{target.id}"
    archived = await case.member.post(
        f"{path}/archive",
        headers={**case.member_headers(), "If-Match": etag(target.updated_at)},
        json={"confirm_name": target.name},
    )
    assert archived.status_code == 200, archived.text
    await _assert_closed(db, room_id, initial)
    restored = await case.member.post(
        f"{path}/restore",
        headers={**case.member_headers(), "If-Match": archived.headers["etag"]},
    )
    assert restored.status_code == 200, restored.text

    await _assert_rejoined(db, room_id, initial, authz)
    [uninterrupted] = await _periods(db, sibling_room)
    assert uninterrupted.id == sibling_period and uninterrupted.ended_at is None
