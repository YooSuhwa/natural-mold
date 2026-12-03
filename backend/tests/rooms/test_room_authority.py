"""Room permissions combine current database membership with the enforced FGA decision."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import CheckQuery, Consistency
from app.authz.fake import FakeAuthz
from app.authz.room_access import (
    authorize_room,
    require_room_creation,
    room_permissions,
    visible_rooms,
)
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.config import settings
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.authz import ResourceGrant
from app.models.organization import OrganizationMember, Tenant
from app.models.room import Room
from app.services.rooms import list_page
from tests.authz.d04_support import Unavailable, allow
from tests.authz.e01_support import OTHER_ORG_ID, OTHER_USER_ID, add_group, make_admin, seed
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import seed_confirmed_membership

ACTOR = unit_context(TEST_USER_ID)


@pytest.fixture
async def tenant(db: AsyncSession) -> Tenant:
    await seed(db)
    company = await db.get(Tenant, TEST_TENANT_ID)
    assert company is not None
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
    await db.flush()
    return company


def new_room(owner: UUID = TEST_USER_ID, org_id: UUID = TEST_ORG_ID) -> Room:
    return Room(user_id=owner, tenant_id=TEST_TENANT_ID, org_id=org_id)


def direct_grant(room: Room, role: str) -> ResourceGrant:
    return ResourceGrant(
        org_id=room.org_id,
        tenant_id=room.tenant_id,
        resource_type="room",
        resource_id=room.id,
        relation=role,
        principal_type="user",
        principal_id=TEST_USER_ID,
    )


def permissions(room: Room, *verbs: str) -> AuthzService:
    return AuthzService(
        FakeAuthz(allow(*[(verb, f"room:{room.id}") for verb in verbs])), mode="enforce"
    )


@pytest.mark.parametrize(
    ("mode", "enforced"),
    [
        ("legacy", set()),
        ("shadow", set()),
        ("enforce", {"room"}),
        ("enforce", {"agent"}),
    ],
)
async def test_single_owner_modes_exclude_shared_rooms_even_with_active_sql_grant(
    db: AsyncSession, tenant: Tenant, mode: AuthzMode, enforced: set[str]
) -> None:
    owned, shared, sibling = new_room(), new_room(OTHER_USER_ID), new_room(org_id=OTHER_ORG_ID)
    db.add_all([owned, shared, sibling])
    await db.flush()
    db.add(direct_grant(shared, "manager"))
    await db.flush()
    service = AuthzService(Unavailable(), mode=mode, enforce_types=frozenset(enforced))

    await require_room_creation(db, ACTOR, authz=service)
    assert await authorize_room(db, ACTOR, owned.id, "can_edit_room", authz=service) == owned
    assert await visible_rooms(db, ACTOR, authz=service) == [owned]
    for hidden in (shared, sibling):
        with pytest.raises(AppError) as error:
            await authorize_room(db, ACTOR, hidden.id, authz=service)
        assert error.value.status == 404

    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.flush()
    assert await visible_rooms(db, ACTOR, authz=service) == [owned]
    assert await authorize_room(db, ACTOR, owned.id, authz=service) == owned
    with pytest.raises(AppError) as disabled:
        await authorize_room(db, ACTOR, owned.id, "can_edit_room", authz=service)
    assert (disabled.value.status, disabled.value.code) == (403, "ROOM_READ_ONLY")


async def test_creation_requires_current_member_and_computed_org_permission(
    db: AsyncSession, tenant: Tenant
) -> None:
    allowed = AuthzService(
        FakeAuthz(allow(("can_create_room", f"organization:{TEST_ORG_ID}"))),
        mode="enforce",
        enforce_types=frozenset({"room", "agent"}),
    )
    await require_room_creation(db, ACTOR, authz=allowed)
    with pytest.raises(AppError) as denied:
        await require_room_creation(db, ACTOR, authz=AuthzService(FakeAuthz(), mode="enforce"))
    assert denied.value.status == 403

    membership = await db.get(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    assert membership is not None
    await db.delete(membership)
    await db.flush()
    with pytest.raises(AppError) as absent:
        await require_room_creation(db, ACTOR, authz=allowed)
    assert (absent.value.status, absent.value.code) == (403, "forbidden")


async def test_disabled_feature_reads_retained_rooms_with_current_access(
    db: AsyncSession, tenant: Tenant
) -> None:
    owned, shared = new_room(), new_room(OTHER_USER_ID)
    shared.archived_at = datetime.now(UTC)
    foreign, unshared = new_room(org_id=OTHER_ORG_ID), new_room(OTHER_USER_ID)
    db.add_all([owned, shared, foreign, unshared])
    await db.flush()
    grant = direct_grant(shared, "member")
    db.add(grant)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await seed_confirmed_membership(db, TEST_USER_ID, owned, shared)
    rows = (owned, shared, foreign, unshared)
    projected = AuthzService(
        FakeAuthz(allow(*[("can_view", f"room:{row.id}") for row in rows])), mode="enforce"
    )

    assert await visible_rooms(db, ACTOR, authz=projected) == [owned]
    assert await visible_rooms(db, ACTOR, archived=True, authz=projected) == [shared]
    for row in (owned, shared):
        assert await authorize_room(db, ACTOR, row.id, authz=projected) == row
    for row in (unshared, foreign):
        for verb in ("can_view", "can_edit_room"):
            with pytest.raises(AppError) as hidden:
                await authorize_room(db, ACTOR, row.id, verb, authz=projected)
            assert hidden.value.status == 404

    with pytest.raises(AppError) as missing_fga:
        await authorize_room(db, ACTOR, shared.id, authz=AuthzService(FakeAuthz(), mode="enforce"))
    assert missing_fga.value.status == 404
    grant.state = "revoked"
    await db.flush()
    assert await visible_rooms(db, ACTOR, archived=True, authz=projected) == []
    with pytest.raises(AppError) as withdrawn:
        await authorize_room(db, ACTOR, shared.id, authz=projected)
    assert withdrawn.value.status == 404


async def test_disabled_feature_blocks_writes_even_for_owner(
    db: AsyncSession, tenant: Tenant
) -> None:
    owned = new_room()
    db.add(owned)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await seed_confirmed_membership(db, TEST_USER_ID, owned)
    writes = (
        "can_post",
        "can_request",
        "can_edit_room",
        "can_manage_members",
        "can_share",
        "can_manage_agents",
        "can_manage_work",
        "can_moderate",
        "can_archive",
        "can_delete",
    )
    service = permissions(owned, "can_view", *writes)
    for verb in writes:
        with pytest.raises(AppError) as disabled:
            await authorize_room(db, ACTOR, owned.id, verb, authz=service)
        assert (disabled.value.status, disabled.value.code) == (403, "ROOM_READ_ONLY"), verb
    with pytest.raises(AppError) as locked:
        await authorize_room(db, ACTOR, owned.id, "can_view", for_update=True, authz=service)
    assert (locked.value.status, locked.value.code) == (403, "ROOM_READ_ONLY")
    with pytest.raises(AppError) as creation:
        await require_room_creation(db, ACTOR, authz=service)
    assert (creation.value.status, creation.value.code) == (403, "ROOM_READ_ONLY")
    assert await room_permissions(db, ACTOR, owned, authz=service) == ["can_view"]


async def test_disabled_feature_keeps_fga_read_checks_and_an_empty_list(
    db: AsyncSession, tenant: Tenant
) -> None:
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.flush()
    unavailable = AuthzService(Unavailable(), mode="enforce")
    assert await visible_rooms(db, ACTOR, authz=unavailable) == []
    owned = new_room()
    db.add(owned)
    await seed_confirmed_membership(db, TEST_USER_ID, owned)
    with pytest.raises(AppError) as detail:
        await authorize_room(db, ACTOR, owned.id, authz=unavailable)
    with pytest.raises(AppError) as listing:
        await visible_rooms(db, ACTOR, authz=unavailable)
    assert all(error.value.status == 503 for error in (detail, listing))


async def test_disabled_feature_preserves_governance_metadata_without_content(
    db: AsyncSession, tenant: Tenant
) -> None:
    shared = new_room(OTHER_USER_ID)
    db.add(shared)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await make_admin(db, TEST_USER_ID)
    service = permissions(shared, "can_govern", "can_view")
    assert (
        await authorize_room(db, ACTOR, shared.id, "can_govern", access="read", authz=service)
        == shared
    )
    with pytest.raises(AppError) as transfer:
        await authorize_room(db, ACTOR, shared.id, "can_govern", for_update=True, authz=service)
    assert (transfer.value.status, transfer.value.code) == (403, "ROOM_READ_ONLY")
    with pytest.raises(AppError) as hidden:
        await authorize_room(db, ACTOR, shared.id, "can_view", authz=service)
    assert hidden.value.status == 404


@pytest.mark.parametrize("company_enabled", [True, False])
async def test_emergency_stop_hides_retained_rooms_until_released(
    db: AsyncSession, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, company_enabled: bool
) -> None:
    owned = new_room()
    db.add(owned)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, company_enabled)
    await seed_confirmed_membership(db, TEST_USER_ID, owned)
    available = permissions(owned, "can_view", "can_edit_room")
    assert await authorize_room(db, ACTOR, owned.id, authz=available) == owned

    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    unavailable = AuthzService(Unavailable(), mode="enforce")
    with pytest.raises(AppError) as creation:
        await require_room_creation(db, ACTOR, authz=unavailable)
    with pytest.raises(AppError) as listing:
        await visible_rooms(db, ACTOR, authz=unavailable)
    with pytest.raises(AppError) as detail:
        await authorize_room(db, ACTOR, owned.id, authz=unavailable)
    with pytest.raises(AppError) as edit:
        await authorize_room(db, ACTOR, owned.id, "can_edit_room", authz=unavailable)
    assert all(error.value.status == 404 for error in (creation, listing, detail, edit))

    monkeypatch.setattr(settings, "projects_rooms_enabled", True)
    assert await visible_rooms(db, ACTOR, authz=available) == [owned]
    if company_enabled:
        assert await authorize_room(db, ACTOR, owned.id, "can_edit_room", authz=available) == owned
    else:
        with pytest.raises(AppError) as disabled:
            await authorize_room(db, ACTOR, owned.id, "can_edit_room", authz=available)
        assert (disabled.value.status, disabled.value.code) == (403, "ROOM_READ_ONLY")


async def test_current_db_and_fga_allow_require_an_open_confirmed_period(
    db: AsyncSession, tenant: Tenant
) -> None:
    shared, another = new_room(OTHER_USER_ID), new_room()
    db.add_all([shared, another])
    await seed_confirmed_membership(db, OTHER_USER_ID, shared)
    owner_access = permissions(another, "can_view")
    with pytest.raises(AppError) as pending_owner:
        await authorize_room(db, ACTOR, another.id, authz=owner_access)
    assert pending_owner.value.status == 404
    await seed_confirmed_membership(db, TEST_USER_ID, another)
    assert await authorize_room(db, ACTOR, another.id, authz=owner_access) == another
    direct = direct_grant(shared, "editor")
    db.add(direct)
    await db.flush()
    service = permissions(shared, "can_view", "can_edit_room")

    with pytest.raises(AppError) as pending:
        await authorize_room(db, ACTOR, shared.id, authz=service)
    assert pending.value.status == 404
    assert await visible_rooms(db, ACTOR, authz=service) == []

    [period] = await seed_confirmed_membership(db, TEST_USER_ID, shared)
    assert await authorize_room(db, ACTOR, shared.id, "can_edit_room", authz=service) == shared
    assert await visible_rooms(db, ACTOR, authz=service) == [shared]

    # A persisted interval without a confirmed source does not satisfy enforced access.
    period.confirmed_sources = None
    await db.flush()
    with pytest.raises(AppError) as unconfirmed:
        await authorize_room(db, ACTOR, shared.id, authz=service)
    assert unconfirmed.value.status == 404
    assert await visible_rooms(db, ACTOR, authz=service) == []

    # The earlier direct share expired. A newer group share has no confirmed period yet.
    before = datetime.now(UTC) - timedelta(days=2)
    deadline = before + timedelta(days=1)
    direct.granted_at, direct.expires_at = before, deadline
    period.joined_at, period.valid_until = before, deadline
    period.confirmed_sources = {"direct": deadline.isoformat()}
    group = await add_group(db, members=(TEST_USER_ID,))
    db.add(
        ResourceGrant(
            tenant_id=shared.tenant_id,
            org_id=shared.org_id,
            resource_type="room",
            resource_id=shared.id,
            relation="editor",
            principal_type="group",
            principal_id=group,
        )
    )
    await db.flush()
    for action in ("can_view", "can_edit_room"):
        with pytest.raises(AppError) as expired:
            await authorize_room(db, ACTOR, shared.id, action, authz=service)
        assert expired.value.status == 404
    assert await visible_rooms(db, ACTOR, authz=service) == []

    period.ended_at, period.valid_until = period.valid_until, None
    await db.flush()
    with pytest.raises(AppError) as ended:
        await authorize_room(db, ACTOR, shared.id, authz=service)
    assert ended.value.status == 404


async def test_stale_projection_cannot_keep_reduced_role_or_revoked_access(
    db: AsyncSession, tenant: Tenant
) -> None:
    shared = new_room(OTHER_USER_ID)
    db.add(shared)
    await db.flush()
    grant = direct_grant(shared, "manager")
    db.add(grant)
    await seed_confirmed_membership(db, TEST_USER_ID, shared)
    service = permissions(shared, "can_view", "can_edit_room", "can_manage_work")

    assert await authorize_room(db, ACTOR, shared.id, "can_manage_work", authz=service) == shared
    grant.relation = "editor"
    await db.flush()
    with pytest.raises(AppError) as forbidden:
        await authorize_room(db, ACTOR, shared.id, "can_manage_work", authz=service)
    assert (forbidden.value.status, forbidden.value.code) == (403, "permission_required")
    assert set(await room_permissions(db, ACTOR, shared, authz=service)) == {
        "can_view",
        "can_edit_room",
    }

    grant.state = "revoked"
    await db.flush()
    assert await visible_rooms(db, ACTOR, authz=service) == []
    with pytest.raises(AppError) as hidden:
        await authorize_room(db, ACTOR, shared.id, "can_edit_room", authz=service)
    assert hidden.value.status == 404
    assert hidden.value.details is None


async def test_enforced_content_needs_fga_view_and_current_organization(
    db: AsyncSession, tenant: Tenant
) -> None:
    owned, sibling = new_room(), new_room(org_id=OTHER_ORG_ID)
    db.add_all([owned, sibling])
    await seed_confirmed_membership(db, TEST_USER_ID, owned)
    service = AuthzService(
        FakeAuthz(
            allow(
                ("can_edit_room", f"room:{owned.id}"),
                ("can_edit_room", f"room:{sibling.id}"),
                ("can_view", f"room:{sibling.id}"),
            )
        ),
        mode="enforce",
    )
    for room in (owned, sibling):
        with pytest.raises(AppError) as hidden:
            await authorize_room(db, ACTOR, room.id, "can_edit_room", authz=service)
        assert hidden.value.status == 404
    assert await visible_rooms(db, ACTOR, authz=service) == []


async def test_governance_allows_lifecycle_without_listing_or_content(
    db: AsyncSession, tenant: Tenant
) -> None:
    room = new_room(OTHER_USER_ID)
    db.add(room)
    await db.flush()
    await make_admin(db, TEST_USER_ID)
    governance = {"can_archive", "can_revoke", "can_delete", "can_govern"}
    service = permissions(room, *governance, "can_view", "can_post", "can_edit_room")

    assert set(await room_permissions(db, ACTOR, room, authz=service)) == governance
    for verb in governance:
        assert await authorize_room(db, ACTOR, room.id, verb, authz=service) == room
    assert await visible_rooms(db, ACTOR, authz=service) == []
    for verb in ("can_view", "can_post", "can_edit_room"):
        with pytest.raises(AppError) as denied:
            await authorize_room(db, ACTOR, room.id, verb, authz=service)
        assert denied.value.status == 404


@dataclass(frozen=True, slots=True)
class BatchRecorder(FakeAuthz):
    batches: list[tuple[int, Consistency]] = field(default_factory=list)
    checked: set[str] = field(default_factory=set)

    async def batch_check(
        self, queries: Sequence[CheckQuery], *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> tuple[bool, ...]:
        checked = {query.object for query in queries}
        assert self.checked.isdisjoint(checked), "The next page repeated previously checked rooms"
        self.checked.update(checked)
        self.batches.append((len(queries), consistency))
        return await FakeAuthz.batch_check(self, queries, consistency=consistency)


async def test_pagination_counts_fga_visible_rows_and_checks_candidates_in_batches(
    db: AsyncSession, tenant: Tenant
) -> None:
    instant = datetime.now(UTC)
    rows = [new_room() for _ in range(216)]
    for index, row in enumerate(rows):
        row.last_activity_at = instant - timedelta(minutes=index)
    db.add_all(rows)
    await seed_confirmed_membership(db, TEST_USER_ID, *rows)
    approved = [rows[index] for index in (2, 210, 214, 215)]
    client = BatchRecorder(allow(*[("can_view", f"room:{row.id}") for row in approved]))
    service = AuthzService(client, mode="enforce")

    assert await visible_rooms(db, ACTOR, offset=1, limit=2, authz=service) == approved[1:3]
    assert any(size > 1 for size, _ in client.batches)
    assert {consistency for _, consistency in client.batches} == {"HIGHER_CONSISTENCY"}


async def test_pagination_advances_through_equal_activity_timestamps(
    db: AsyncSession, tenant: Tenant
) -> None:
    rows = [new_room() for _ in range(105)]
    db.add_all(rows)
    await seed_confirmed_membership(db, TEST_USER_ID, *rows)
    # Normal creation uses the DB timestamp default, which can tie across a page boundary.
    ordered = sorted(rows, key=lambda row: (-row.last_activity_at.timestamp(), row.id))
    client = BatchRecorder(allow(*[("can_view", f"room:{row.id}") for row in rows]))
    service = AuthzService(client, mode="enforce")
    assert await visible_rooms(db, ACTOR, offset=99, limit=4, authz=service) == ordered[99:103]


async def test_listing_handles_literal_wildcards_archived_and_deleted_rows(
    db: AsyncSession, tenant: Tenant
) -> None:
    named, purpose, wildcard, archived, deleted = (new_room() for _ in range(5))
    named.name, purpose.purpose, wildcard.name = "A%_B", "a%_b", "AxxB"
    archived.archived_at = deleted.deleted_at = datetime.now(UTC)
    named.last_activity_at = datetime.now(UTC) - timedelta(days=1)
    rows = (named, purpose, wildcard, archived, deleted)
    db.add_all(rows)
    await seed_confirmed_membership(db, TEST_USER_ID, named, purpose, wildcard, archived)
    service = AuthzService(
        FakeAuthz(allow(*[("can_view", f"room:{row.id}") for row in rows])), mode="enforce"
    )

    page = await list_page(
        db,
        ACTOR,
        service,
        search="a%_b",
        archived=False,
        include_archived=False,
        offset=0,
        limit=50,
        include_room_id=None,
    )
    assert [item.id for item in page.items] == [purpose.id, named.id]
    assert await visible_rooms(db, ACTOR, archived=True, authz=service) == [archived]
    with pytest.raises(AppError) as gone:
        await authorize_room(db, ACTOR, deleted.id, authz=service)
    assert gone.value.status == 404


async def test_enforced_outage_fails_closed_for_list_create_and_detail(
    db: AsyncSession, tenant: Tenant
) -> None:
    owned = new_room()
    db.add(owned)
    await seed_confirmed_membership(db, TEST_USER_ID, owned)
    service = AuthzService(Unavailable(), mode="enforce")
    with pytest.raises(AppError) as detail:
        await authorize_room(db, ACTOR, owned.id, authz=service)
    with pytest.raises(AppError) as listing:
        await visible_rooms(db, ACTOR, authz=service)
    with pytest.raises(AppError) as creation:
        await require_room_creation(db, ACTOR, authz=service)
    assert all(error.value.status == 503 for error in (detail, listing, creation))
