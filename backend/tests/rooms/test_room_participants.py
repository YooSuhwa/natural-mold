from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_config
from app.authz.fake import FakeAuthz
from app.authz.pending_markers import PendingMarkers
from app.authz.revocation_overlay import DbRevocationOverlay
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.authz.share_targets import SHARE_TYPES
from app.authz.share_transfer import transfer
from app.config import settings
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.authz import ResourceGrant
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.room import Room, RoomAgent
from app.schemas.grant import OwnershipTransfer
from app.services.agent_lifecycle import archive_agent, restore_agent
from app.services.agent_purge_service import purge_agent
from app.services.agent_purge_types import AgentPurgeCommand
from app.services.room_membership import confirm_room_members
from app.services.rooms_participants import (
    agent_candidates,
    invite_agent,
    participants,
    remove_agent,
    update_agent_role,
)
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, allow, seed_scope
from tests.authz.e01_support import make_admin
from tests.authz.h01_support import tuples
from tests.authz.revocation_testkit import revoke
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import (
    TEST_USER_ID,
    TestSession,
    make_agent,
    make_model,
    override_get_current_user,
)


def new_room() -> Room:
    return Room(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)


@pytest.fixture
async def room(db: AsyncSession) -> Room:
    await seed_scope(db)
    row = new_room()
    db.add(row)
    await db.flush()
    return row


@pytest.fixture
async def model(db: AsyncSession) -> Model:
    return await make_model(db)


def consumer_grant(agent: Agent) -> ResourceGrant:
    return ResourceGrant(
        tenant_id=agent.tenant_id,
        org_id=agent.org_id,
        resource_type="agent",
        resource_id=agent.id,
        relation="consumer",
        principal_type="user",
        principal_id=TEST_USER_ID,
    )


def runnable(
    *agents: Agent, mode: AuthzMode = "enforce", types: frozenset[str] = frozenset()
) -> AuthzService:
    client = FakeAuthz(allow(*[("can_run", f"agent:{agent.id}") for agent in agents]))
    return AuthzService(client, mode=mode, enforce_types=types)


async def test_two_rooms_can_assign_distinct_roles_without_granting_agent_access(
    db: AsyncSession, room: Room, model: Model
) -> None:
    second = new_room()
    db.add(second)
    agent = await make_agent(
        db, model_id=model.id, name="Analysis agent", system_prompt="private global instructions"
    )
    viewer_grant = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        relation="member",
        principal_type="user",
        principal_id=OTHER_USER_ID,
    )
    db.add(viewer_grant)
    await db.flush()
    manager = unit_context(TEST_USER_ID)
    authz = AuthzService(
        FakeAuthz(
            allow(
                ("can_view", f"room:{room.id}"),
                ("can_view", f"room:{second.id}"),
                ("can_run", f"agent:{agent.id}"),
            )
            | tuples(OTHER_USER_ID, ("can_view", f"room:{room.id}"))
        ),
        mode="enforce",
    )
    assert (await participants(db, manager, room, authz)).humans == []
    assert await confirm_room_members(db, room, authz)
    assert await confirm_room_members(db, second, authz)
    first_out, created = await invite_agent(
        db, manager, room, authz, agent_id=agent.id, role="writer"
    )
    assert created
    second_out, created = await invite_agent(
        db, manager, second, authz, agent_id=agent.id, role="researcher"
    )
    assert created and second_out.role == "researcher"
    assert first_out.model_dump() == {
        "agent_id": agent.id,
        "display_name": f"Agent {agent.id.hex[:8]}",
        "role": "writer",
        "availability": "available",
    }
    assert (await agent_candidates(db, manager, room, authz, search="", limit=5)).items == []
    repeated, created = await invite_agent(
        db, manager, room, authz, agent_id=agent.id, role="writer"
    )
    assert (repeated, created) == (first_out, False)
    with pytest.raises(AppError) as duplicate:
        await invite_agent(db, manager, room, authz, agent_id=agent.id, role="reviewer")
    assert duplicate.value.status == 409

    viewer = unit_context(OTHER_USER_ID)
    roster = await participants(db, viewer, room, runnable())
    assert roster.agents == [first_out]
    assert {person.user_id for person in roster.humans} == {manager.user_id, viewer.user_id}
    assert all("email" not in person.model_dump() for person in roster.humans)
    reviewed, changed = await update_agent_role(
        db, manager, room, runnable(), agent_id=agent.id, role="reviewer", is_team_lead=True
    )
    assert changed and reviewed.role == "reviewer" and reviewed.is_team_lead
    assert not second_out.is_team_lead
    _, changed = await update_agent_role(
        db, manager, room, runnable(), agent_id=agent.id, role="reviewer"
    )
    assert not changed
    assert (await participants(db, viewer, room, runnable())).agents == [reviewed]
    other_roster = await participants(db, manager, second, authz)
    assert other_roster.agents == [second_out]
    assert [person.user_id for person in other_roster.humans] == [manager.user_id]
    await remove_agent(db, manager, room, runnable(), agent_id=agent.id)
    await db.commit()
    assert (await participants(db, manager, room, authz)).agents == []
    assert (await participants(db, manager, second, authz)).agents == [second_out]
    with pytest.raises(AppError) as missing:
        await remove_agent(db, manager, room, authz, agent_id=agent.id)
    assert missing.value.status == 404
    await db.refresh(agent)
    assert (agent.user_id, agent.name, agent.system_prompt) == (
        TEST_USER_ID,
        "Analysis agent",
        "private global instructions",
    )
    assert list(await db.scalars(select(ResourceGrant.id))) == [viewer_grant.id]


@pytest.mark.parametrize("stale_openfga_allow", [False, True])
async def test_fresh_can_run_required_after_candidate_search(
    db: AsyncSession, room: Room, model: Model, stale_openfga_allow: bool
) -> None:
    manager = unit_context(TEST_USER_ID)
    agent = await make_agent(
        db, model_id=model.id, user_id=OTHER_USER_ID, name="Writer", description="fixture topic"
    )
    grant = consumer_grant(agent)
    db.add(grant)
    await db.flush()
    results = await agent_candidates(db, manager, room, runnable(agent), search="topic", limit=10)
    assert [item.model_dump() for item in results.items] == [
        {"agent_id": agent.id, "display_name": "Writer"}
    ]

    authz = runnable()
    if stale_openfga_allow:
        agent_ref = f"agent:{agent.id}"
        await revoke(db, room.org_id, room.tenant_id, "grant", agent_ref, f"user:{TEST_USER_ID}")
        authz = AuthzService(
            FakeAuthz(allow(("can_run", agent_ref))),
            mode="enforce",
            overlay=DbRevocationOverlay(TestSession, hint=PendingMarkers()),
        )
    assert (await agent_candidates(db, manager, room, authz, search="topic", limit=10)).items == []
    with pytest.raises(AppError) as denied:
        await invite_agent(db, manager, room, authz, agent_id=agent.id, role="member")
    assert denied.value.status == 404
    assert await db.scalar(select(RoomAgent.id)) is None


async def test_archived_and_restored_memberships_require_a_new_invitation(
    db: AsyncSession, room: Room, model: Model
) -> None:
    other = new_room()
    db.add(other)
    agent = await make_agent(db, model_id=model.id, name="Private candidate label")
    manager = unit_context(TEST_USER_ID)
    authz = runnable(agent)
    original, _ = await invite_agent(db, manager, room, authz, agent_id=agent.id, role="writer")
    await invite_agent(db, manager, other, authz, agent_id=agent.id, role="reviewer")
    agent.name = "Private revised label"
    await db.commit()
    assert (await participants(db, manager, room, authz)).agents == [original]
    actor = await override_get_current_user()
    await archive_agent(db, actor, agent.id)
    await db.commit()
    unavailable = original.model_copy(update={"availability": "unavailable"})
    assert (await participants(db, manager, room, authz)).agents == [unavailable]
    with pytest.raises(AppError) as blocked:
        await update_agent_role(db, manager, room, authz, agent_id=agent.id, role="member")
    assert blocked.value.status == 409

    await restore_agent(db, actor, agent.id)
    await db.commit()
    assert (await participants(db, manager, room, authz)).agents == [unavailable]
    [unopened] = (await participants(db, manager, other, authz)).agents
    assert unopened.availability == "unavailable" and unopened.role == "reviewer"
    assert (await agent_candidates(db, manager, room, authz, search="", limit=5)).items == []
    with pytest.raises(AppError) as duplicate:
        await invite_agent(db, manager, room, authz, agent_id=agent.id, role="writer")
    assert duplicate.value.status == 409
    await remove_agent(db, manager, room, authz, agent_id=agent.id)
    [candidate] = (await agent_candidates(db, manager, room, authz, search="", limit=5)).items
    assert candidate.display_name == "Private revised label"
    invited, created = await invite_agent(
        db, manager, room, authz, agent_id=agent.id, role="writer"
    )
    assert created and invited == original


async def test_transferring_agent_away_and_back_does_not_reactivate_invitation(
    db: AsyncSession, room: Room, model: Model
) -> None:
    unopened = new_room()
    db.add(unopened)
    agent = await make_agent(db, model_id=model.id)
    other_agent = await make_agent(db, model_id=model.id, name="Other owner-independent fixture")
    manager = unit_context(TEST_USER_ID)
    authz = runnable(agent, other_agent)
    original, _ = await invite_agent(db, manager, room, authz, agent_id=agent.id, role="writer")
    await invite_agent(db, manager, unopened, authz, agent_id=agent.id, role="writer")
    unaffected, _ = await invite_agent(
        db, manager, unopened, authz, agent_id=other_agent.id, role="member"
    )
    await db.commit()
    owners_only = runnable(mode="legacy")
    await transfer(
        db,
        owners_only,
        manager,
        SHARE_TYPES["agent"],
        agent.id,
        OwnershipTransfer(new_owner_id=OTHER_USER_ID),
    )
    await db.commit()
    agent.name = "New owner's private label"
    await db.commit()
    unavailable = original.model_copy(update={"availability": "unavailable"})
    assert (await participants(db, manager, room, authz)).agents == [unavailable]
    await transfer(
        db,
        owners_only,
        unit_context(OTHER_USER_ID),
        SHARE_TYPES["agent"],
        agent.id,
        OwnershipTransfer(new_owner_id=TEST_USER_ID),
    )
    await db.commit()
    roster = await participants(db, manager, unopened, authz)
    assert {item.agent_id: item for item in roster.agents} == {
        original.agent_id: unavailable,
        unaffected.agent_id: unaffected,
    }
    detached = await db.execute(
        select(
            RoomAgent.room_id,
            RoomAgent.agent_id,
            RoomAgent.agent_name_snapshot,
            RoomAgent.agent_owner_id_snapshot,
        ).where(RoomAgent.agent_id_snapshot == agent.id)
    )
    assert set(detached.tuples()) == {
        (room.id, None, original.display_name, TEST_USER_ID),
        (unopened.id, None, original.display_name, TEST_USER_ID),
    }
    with pytest.raises(AppError) as blocked:
        await update_agent_role(db, manager, room, authz, agent_id=agent.id, role="researcher")
    assert blocked.value.status == 409
    await remove_agent(db, manager, room, authz, agent_id=agent.id)
    admitted, created = await invite_agent(
        db, manager, room, authz, agent_id=agent.id, role="reviewer"
    )
    assert created and admitted.availability == "available"


async def test_purged_member_retains_room_identity_and_does_not_hide_other_candidates(
    db: AsyncSession, room: Room, model: Model, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_config, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "agent_image_dir", str(tmp_path / "images"))
    await make_admin(db, TEST_USER_ID)
    source = await make_agent(db, model_id=model.id, name="Purge fixture")
    other = await make_agent(db, model_id=model.id, name="Other candidate")
    actor = await override_get_current_user()
    manager = unit_context(actor.id)
    authz = runnable(source, other)
    invited, _ = await invite_agent(db, manager, room, authz, agent_id=source.id, role="researcher")
    await db.commit()
    await archive_agent(db, actor, source.id)
    await db.commit()
    receipt = await purge_agent(AgentPurgeCommand(db, actor, source.id, "Purge fixture"))
    assert receipt.state == "completed"
    assert await db.get(Agent, invited.agent_id) is None

    assert (await participants(db, manager, room, authz)).agents == [
        invited.model_copy(update={"availability": "unavailable"})
    ]
    [candidate] = (await agent_candidates(db, manager, room, authz, search="", limit=5)).items
    assert candidate.agent_id == other.id
    await remove_agent(db, manager, room, authz, agent_id=invited.agent_id)
    assert (await participants(db, manager, room, authz)).agents == []
    with pytest.raises(AppError) as disappeared:
        await invite_agent(db, manager, room, authz, agent_id=invited.agent_id, role="member")
    assert disappeared.value.status == 404


@pytest.mark.parametrize(
    ("mode", "types"),
    [
        ("legacy", frozenset()),
        ("shadow", frozenset()),
        ("enforce", frozenset({"agent"})),
        ("enforce", frozenset({"room"})),
    ],
)
async def test_single_person_mode_permits_only_owned_agents(
    db: AsyncSession, room: Room, model: Model, mode: AuthzMode, types: frozenset[str]
) -> None:
    manager = unit_context(TEST_USER_ID)
    owned = await make_agent(db, model_id=model.id, name="Owned")
    shared = await make_agent(db, model_id=model.id, user_id=OTHER_USER_ID, name="Shared")
    db.add(consumer_grant(shared))
    await db.flush()
    authz = runnable(owned, shared, mode=mode, types=types)
    results = await agent_candidates(db, manager, room, authz, search="", limit=10)
    assert [candidate.agent_id for candidate in results.items] == [owned.id]
    with pytest.raises(AppError) as denied:
        await invite_agent(db, manager, room, authz, agent_id=shared.id, role="member")
    assert denied.value.status == 404
    admitted, created = await invite_agent(
        db, manager, room, authz, agent_id=owned.id, role="member"
    )
    assert created and admitted.agent_id == owned.id


async def test_candidates_and_direct_invites_exclude_foreign_archived_and_runtime_agents(
    db: AsyncSession, room: Room, model: Model
) -> None:
    manager = unit_context(TEST_USER_ID)
    tenant = Tenant(name="Foreign", slug="room-foreign", secrets_namespace="room-foreign")
    db.add(tenant)
    await db.flush()
    org = Organization(tenant_id=tenant.id, name="Foreign", slug="room-foreign-org")
    db.add(org)
    await db.flush()
    sibling = await make_agent(db, model_id=model.id, org_id=OTHER_ORG_ID)
    foreign = await make_agent(db, model_id=model.id, tenant_id=tenant.id, org_id=org.id)
    archived = await make_agent(db, model_id=model.id, archived_at=datetime.now(UTC))
    internal = await make_agent(db, model_id=model.id, runtime_profile="agent_builder")
    allowed = await make_agent(
        db, model_id=model.id, name="Z eligible", description="fixture topic"
    )
    denied = await make_agent(db, model_id=model.id, name="A denied", description="fixture topic")
    authz = runnable(allowed, sibling, foreign, archived, internal)
    results = await agent_candidates(db, manager, room, authz, search="", limit=1)
    assert [candidate.agent_id for candidate in results.items] == [allowed.id]

    async def denial_for(agent_id: UUID) -> tuple[int, str]:
        with pytest.raises(AppError) as caught:
            await invite_agent(db, manager, room, authz, agent_id=agent_id, role="member")
        return caught.value.status, caught.value.code

    absent = await denial_for(uuid4())
    assert absent[0] == 404
    for row in (sibling, foreign, archived, internal, denied):
        assert await denial_for(row.id) == absent
    assert await db.scalar(select(RoomAgent.id)) is None
