from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import runtime
from app.authz.grants import GrantRequest, GrantService, GrantTarget
from app.authz.outbox import process_outbox
from app.authz.room_membership import effective_room_role, room_member_predicate
from app.authz.service import AuthzService
from app.authz.share_targets import SHARE_TYPES
from app.authz.share_transfer import transfer_row
from app.models.authz import ResourceGrant
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.organization_group import Group, GroupMember, OrgInvitation
from app.models.room import Room
from app.models.user import User
from app.schemas.grant import OwnershipTransfer
from app.services.room_membership import reconcile_room_members, room_people
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, seed_scope
from tests.authz.grant_testkit import Clock
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession, make_user
from tests.rooms.member_period_fixture import Projection, confirm, periods, source_changed

START = datetime(2030, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.fixture
async def room(db: AsyncSession) -> Room:
    await seed_scope(db)
    row = Room(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID)
    db.add(row)
    await db.flush()
    return row


@pytest.fixture
def projection(monkeypatch: pytest.MonkeyPatch) -> Projection:
    remote = Projection(visible={f"user:{TEST_USER_ID}", f"user:{OTHER_USER_ID}"})
    monkeypatch.setattr(runtime, "_current", AuthzService(remote, mode="enforce"))
    return remote


async def commit_sources(
    db: AsyncSession, room: Room, projection: Projection, *, now: datetime
) -> None:
    await source_changed(db, room, projection, now)
    assert await confirm(room, projection, now)


def share(
    room: Room, principal_id: UUID, *, kind: str = "user", role: str = "member"
) -> ResourceGrant:
    return ResourceGrant(
        org_id=room.org_id,
        tenant_id=room.tenant_id,
        resource_type="room",
        resource_id=room.id,
        principal_type=kind,
        principal_id=principal_id,
        relation=role,
        granted_at=START,
    )


async def test_grant_revoke_and_regrant_persist_every_transition_without_readers(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    clock = Clock()
    clock.now = START
    grants = GrantService(clock=clock)
    ctx = unit_context(TEST_USER_ID)
    target = GrantTarget("room", room.id)
    request = GrantRequest("member", "user", OTHER_USER_ID)
    room.journal_seq = 12
    first = await grants.grant(db, ctx, target, request)
    await db.commit()
    assert (
        await process_outbox(TestSession, projection, now=clock.now)
    ).processed == first.outbox_ids
    assert await confirm(room, projection, clock.now)
    lost_at = clock.tick(60)
    await grants.revoke(db, ctx, first.grant.id)
    await db.commit()
    room.journal_seq = 30
    returned_at = clock.tick(60)
    await grants.grant(db, ctx, target, request)
    await db.commit()

    drained = await process_outbox(TestSession, projection, now=returned_at)
    assert drained.processed and not drained.failed and not drained.deferred
    assert await confirm(room, projection, returned_at)

    closed, reopened = await periods(room, OTHER_USER_ID)
    assert closed.joined_at.replace(tzinfo=UTC) == START
    assert closed.ended_at is not None and closed.ended_at.replace(tzinfo=UTC) == lost_at
    assert reopened.id != closed.id and reopened.joined_at.replace(tzinfo=UTC) == returned_at
    assert reopened.ended_at is None
    assert (closed.joined_seq, reopened.joined_seq) == (12, 30)
    [owner] = await periods(room, TEST_USER_ID)
    assert owner.joined_seq == 12


@pytest.mark.parametrize("keep_manager", [True, False])
async def test_transferred_owner_and_retained_manager_wait_for_their_new_paths(
    db: AsyncSession, room: Room, projection: Projection, keep_manager: bool
) -> None:
    clock = Clock()
    clock.now = datetime.now(UTC) - MINUTE
    ctx = unit_context(TEST_USER_ID)
    await GrantService(clock=clock).grant(
        db, ctx, GrantTarget("room", room.id), GrantRequest("editor", "user", OTHER_USER_ID)
    )
    await db.commit()
    assert (await process_outbox(TestSession, projection, now=clock.now)).processed
    assert await confirm(room, projection, clock.now)
    await transfer_row(
        db,
        AuthzService(projection, mode="enforce"),
        ctx,
        SHARE_TYPES["room"],
        room,
        OwnershipTransfer(new_owner_id=OTHER_USER_ID, keep_manager=keep_manager),
    )
    await db.commit()

    [old_editor] = await periods(room, OTHER_USER_ID)
    [old_owner] = await periods(room, TEST_USER_ID)
    assert old_editor.joined_at.replace(tzinfo=UTC) == clock.now and old_editor.ended_at is not None
    assert old_owner.joined_at.replace(tzinfo=UTC) == clock.now and old_owner.ended_at is not None
    assert not await confirm(room, projection, datetime.now(UTC))
    drained = await process_outbox(TestSession, projection)
    assert drained.processed and not drained.failed and not drained.deferred
    confirmed_at = datetime.now(UTC)
    assert await confirm(room, projection, confirmed_at)

    closed, new_owner = await periods(room, OTHER_USER_ID)
    assert closed.id == old_editor.id and new_owner.id != old_editor.id
    assert new_owner.joined_at.replace(tzinfo=UTC) == confirmed_at and new_owner.ended_at is None
    former, *rejoined = await periods(room, TEST_USER_ID)
    assert former.id == old_owner.id
    if keep_manager:
        [manager] = rejoined
        assert manager.id != old_owner.id and manager.joined_at.replace(tzinfo=UTC) == confirmed_at
        assert manager.ended_at is None
    else:
        assert rejoined == []
    people = await room_people(db, room, include_shared=True)
    expected = [(OTHER_USER_ID, "owner", ("owner",))]
    if keep_manager:
        expected.append((TEST_USER_ID, "manager", ("direct",)))
    assert [(p.user_id, p.role, p.sources) for p in people] == expected


async def test_transfer_preserves_the_new_owners_confirmed_group_access(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    group = Group(org_id=room.org_id, tenant_id=room.tenant_id, name="Designers")
    db.add(group)
    await db.flush()
    db.add(
        GroupMember(
            org_id=room.org_id, tenant_id=room.tenant_id, group_id=group.id, user_id=OTHER_USER_ID
        )
    )
    db.add(share(room, group.id, kind="group"))
    await commit_sources(db, room, projection, now=datetime.now(UTC) - MINUTE)
    [member] = await periods(room, OTHER_USER_ID)

    await transfer_row(
        db,
        AuthzService(projection, mode="enforce"),
        unit_context(TEST_USER_ID),
        SHARE_TYPES["room"],
        room,
        OwnershipTransfer(new_owner_id=OTHER_USER_ID),
    )
    await db.commit()
    [surviving] = await periods(room, OTHER_USER_ID)
    assert surviving.id == member.id and surviving.ended_at is None
    drained = await process_outbox(TestSession, projection)
    assert drained.processed and not drained.failed and not drained.deferred
    assert await confirm(room, projection, datetime.now(UTC))
    [new_owner] = await periods(room, OTHER_USER_ID)
    assert new_owner.id == member.id and new_owner.ended_at is None


async def test_replacing_a_groups_only_grant_requires_a_new_confirmation(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    group = Group(org_id=room.org_id, tenant_id=room.tenant_id, name="Authors")
    db.add(group)
    await db.flush()
    db.add(
        GroupMember(
            org_id=room.org_id, tenant_id=room.tenant_id, group_id=group.id, user_id=OTHER_USER_ID
        )
    )
    editor = share(room, group.id, kind="group", role="editor")
    db.add(editor)
    await commit_sources(db, room, projection, now=START)

    editor.state = "revoking"
    member = share(room, group.id, kind="group")
    member.granted_at = START + MINUTE
    db.add(member)
    await source_changed(db, room, projection, START + MINUTE)
    [closed] = await periods(room, OTHER_USER_ID)
    assert closed.ended_at is not None and closed.ended_at.replace(tzinfo=UTC) == START + MINUTE

    assert await confirm(room, projection, START + 2 * MINUTE)
    first, rejoined = await periods(room, OTHER_USER_ID)
    assert first.id == closed.id and rejoined.id != closed.id
    assert (
        rejoined.joined_at.replace(tzinfo=UTC) == START + 2 * MINUTE and rejoined.ended_at is None
    )


async def test_legacy_rooms_open_only_the_owners_period_from_current_sources(
    db: AsyncSession, room: Room
) -> None:
    db.add(share(room, OTHER_USER_ID))
    await reconcile_room_members(db, room, now=START, authz=runtime.legacy_service())
    await db.commit()
    [owner] = await periods(room, TEST_USER_ID)
    assert owner.joined_at.replace(tzinfo=UTC) == START and owner.ended_at is None
    assert await periods(room, OTHER_USER_ID) == []
    [person] = await room_people(db, room, include_shared=False)
    assert (person.user_id, person.sources) == (TEST_USER_ID, ("owner",))


async def test_roster_deduplicates_authority_and_only_final_loss_ends_period(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    group = Group(org_id=room.org_id, tenant_id=room.tenant_id, name="Room editors")
    db.add(group)
    await db.flush()
    for uid in (TEST_USER_ID, OTHER_USER_ID):
        db.add(
            GroupMember(
                org_id=room.org_id, tenant_id=room.tenant_id, group_id=group.id, user_id=uid
            )
        )
    direct = share(room, OTHER_USER_ID, role="manager")
    inherited = share(room, group.id, kind="group", role="editor")
    db.add_all([direct, inherited])
    await commit_sources(db, room, projection, now=START)
    roster = await room_people(db, room, include_shared=True, now=START)
    assert [(person.user_id, person.role, person.sources) for person in roster] == [
        (TEST_USER_ID, "owner", ("owner", "group")),
        (OTHER_USER_ID, "manager", ("direct", "group")),
    ]
    ctx = unit_context(OTHER_USER_ID)
    assert await effective_room_role(db, ctx, room.id, now=START) == "manager"
    [original] = await periods(room, OTHER_USER_ID)
    first_id = original.id
    [owner] = await room_people(db, room, include_shared=False, now=START)
    assert (owner.user_id, owner.sources) == (TEST_USER_ID, ("owner",))

    direct.state = "revoking"
    await commit_sources(db, room, projection, now=START + MINUTE)
    [still_present] = await periods(room, OTHER_USER_ID)
    assert still_present.id == first_id and still_present.ended_at is None
    roster = await room_people(db, room, include_shared=True, now=START + MINUTE)
    assert (roster[1].role, roster[1].sources) == ("editor", ("group",))
    assert await effective_room_role(db, ctx, room.id, now=START + MINUTE) == "editor"
    visible = select(Room.id).where(room_member_predicate(ctx, now=START + MINUTE))
    assert list(await db.scalars(visible)) == [room.id]

    inherited.state = "revoking"
    await commit_sources(db, room, projection, now=START + 2 * MINUTE)
    assert await effective_room_role(db, ctx, room.id, now=START + 2 * MINUTE) is None
    visible = select(Room.id).where(room_member_predicate(ctx, now=START + 2 * MINUTE))
    assert list(await db.scalars(visible)) == []
    newly_granted = share(room, OTHER_USER_ID)
    newly_granted.granted_at = START + 3 * MINUTE
    db.add(newly_granted)
    await commit_sources(db, room, projection, now=START + 3 * MINUTE)
    closed, rejoined = await periods(room, OTHER_USER_ID)
    assert closed.id == first_id and closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == START + 2 * MINUTE
    assert rejoined.id != closed.id and rejoined.ended_at is None
    assert rejoined.joined_at.replace(tzinfo=UTC) == START + 3 * MINUTE
    [unchanged_owner] = await periods(room, TEST_USER_ID)
    assert unchanged_owner.ended_at is None


async def test_expiry_and_renewal_after_a_gap_rotate_without_a_reader_or_expiry_job(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    direct = share(room, OTHER_USER_ID)
    direct.expires_at = START + MINUTE
    db.add(direct)
    await commit_sources(db, room, projection, now=START)
    [active] = await periods(room, OTHER_USER_ID)
    old_id = active.id
    # GrantService may renew the same active grant row before the expiry worker visits it.
    direct.granted_at = START + 2 * MINUTE
    direct.expires_at = START + 3 * MINUTE
    await commit_sources(db, room, projection, now=START + 2 * MINUTE)
    closed, renewed = await periods(room, OTHER_USER_ID)
    assert closed.id == old_id and closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == START + MINUTE
    assert renewed.id != old_id and renewed.ended_at is None
    assert renewed.joined_at.replace(tzinfo=UTC) == START + 2 * MINUTE
    assert renewed.valid_until is not None
    assert renewed.valid_until.replace(tzinfo=UTC) == START + 3 * MINUTE
    at_expiry = await room_people(db, room, include_shared=True, now=START + 3 * MINUTE)
    assert [person.user_id for person in at_expiry] == [TEST_USER_ID]
    ctx = unit_context(OTHER_USER_ID)
    assert await effective_room_role(db, ctx, room.id, now=START + 3 * MINUTE) is None
    visible = select(Room.id).where(room_member_predicate(ctx, now=START + 3 * MINUTE))
    assert list(await db.scalars(visible)) == []


async def test_latest_effective_grant_expiry_ends_one_continuous_membership(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    manager = share(room, OTHER_USER_ID, role="manager")
    manager.expires_at = START + MINUTE
    member = share(room, OTHER_USER_ID)
    member.expires_at = START + 3 * MINUTE
    db.add_all([manager, member])
    await commit_sources(db, room, projection, now=START)
    [active] = await periods(room, OTHER_USER_ID)
    assert (
        active.valid_until is not None
        and active.valid_until.replace(tzinfo=UTC) == member.expires_at
    )
    ctx = unit_context(OTHER_USER_ID)
    assert await effective_room_role(db, ctx, room.id, now=START + MINUTE) == "member"

    await commit_sources(db, room, projection, now=START + 4 * MINUTE)
    [closed] = await periods(room, OTHER_USER_ID)
    assert closed.id == active.id and closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == member.expires_at


async def test_pending_invitation_and_foreign_grants_do_not_create_membership(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    pending = await make_user(db)
    db.add(
        OrgInvitation(
            org_id=room.org_id,
            tenant_id=room.tenant_id,
            email=pending.email,
            token_hash=uuid4().hex,
            created_at=START,
            expires_at=START + MINUTE,
        )
    )
    other_org = share(room, OTHER_USER_ID)
    other_org.org_id = OTHER_ORG_ID
    foreign_tenant = Tenant(name="Other", slug="other", secrets_namespace="other")
    db.add(foreign_tenant)
    await db.flush()
    foreign_org = Organization(tenant_id=foreign_tenant.id, name="External", slug="external")
    db.add(foreign_org)
    await db.flush()
    other_tenant = share(room, OTHER_USER_ID, role="manager")
    other_tenant.org_id, other_tenant.tenant_id = foreign_org.id, foreign_tenant.id
    db.add_all([share(room, pending.id), other_org, other_tenant])
    await commit_sources(db, room, projection, now=START)
    roster = await room_people(db, room, include_shared=True, now=START)
    assert [p.user_id for p in roster] == [TEST_USER_ID]
    assert await periods(room, pending.id) == []
    assert await periods(room, OTHER_USER_ID) == []


async def test_unresolved_custom_condition_cannot_start_or_extend_a_period(
    db: AsyncSession, room: Room, projection: Projection
) -> None:
    conditional = share(room, OTHER_USER_ID, role="manager")
    conditional.condition_name = "unavailable_condition"
    db.add(conditional)
    await commit_sources(db, room, projection, now=START)
    assert await periods(room, OTHER_USER_ID) == []

    actual = share(room, OTHER_USER_ID)
    actual.expires_at = START + 2 * MINUTE
    db.add(actual)
    await commit_sources(db, room, projection, now=START + MINUTE)
    people = await room_people(db, room, include_shared=True, now=START + MINUTE)
    assert [(p.user_id, p.role) for p in people] == [
        (TEST_USER_ID, "owner"),
        (OTHER_USER_ID, "member"),
    ]
    await commit_sources(db, room, projection, now=START + 3 * MINUTE)
    [closed] = await periods(room, OTHER_USER_ID)
    assert closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == START + 2 * MINUTE


@pytest.mark.parametrize(
    "removed", ["account", "org_member", "tenant_member", "org", "tenant", "room"]
)
async def test_current_authority_ends_a_persisted_period(
    db: AsyncSession, room: Room, projection: Projection, removed: str
) -> None:
    db.add(share(room, OTHER_USER_ID))
    await commit_sources(db, room, projection, now=START)
    [original] = await periods(room, OTHER_USER_ID)
    if removed == "account":
        account = await db.get(User, OTHER_USER_ID)
        assert account is not None
        account.is_active = False
    elif removed == "org_member":
        org_member = await db.get(OrganizationMember, (room.org_id, OTHER_USER_ID))
        assert org_member is not None
        org_member.status = "removed"
    elif removed == "tenant_member":
        tenant_member = await db.get(TenantMember, (room.tenant_id, OTHER_USER_ID))
        assert tenant_member is not None
        tenant_member.status = "suspended"
    elif removed == "org":
        org = await db.get(Organization, room.org_id)
        assert org is not None
        org.status = "suspended"
    elif removed == "tenant":
        tenant = await db.get(Tenant, room.tenant_id)
        assert tenant is not None
        tenant.status = "suspended"
    else:
        room.deleted_at = START + MINUTE
    await commit_sources(db, room, projection, now=START + MINUTE)
    roster = await room_people(db, room, include_shared=True, now=START + MINUTE)
    assert OTHER_USER_ID not in {p.user_id for p in roster}
    [closed] = await periods(room, OTHER_USER_ID)
    assert closed.id == original.id and closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == START + MINUTE
