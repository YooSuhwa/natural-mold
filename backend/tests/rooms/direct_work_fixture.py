"""Confirmed Room members and fixed stage 3-2 messages for service integration tests."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.conversation_gate.policy import read_admission_policy
from app.conversation_gate.room_delivery import (
    ROOM_ASSIGNMENT_FIXTURE_TEXT,
    room_message_digest,
    room_policy_semantic_digest,
)
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.agent import Agent
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.models.room_work import RoomMessage
from app.models.user import User
from app.services.rooms_participants import invite_agent
from tests.authz.d04_support import allow, seed_scope
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, make_agent, make_model
from tests.rooms.member_period_fixture import seed_confirmed_membership


@dataclass(frozen=True)
class DirectWork:
    actor: OrgContext
    room: Room
    agents: tuple[Agent, ...]
    period: RoomMemberPeriod
    message: RoomMessage
    authz: AuthzService


def direct_work_authz(
    room: Room, agents: Sequence[Agent], *, extra: Iterable[tuple[str, str, str]] = ()
) -> AuthzService:
    room_ref = f"room:{room.id}"
    owner_permissions = allow(
        ("can_view", room_ref),
        ("can_post", room_ref),
        ("can_request", room_ref),
        ("can_manage_work", room_ref),
        *[("can_run", f"agent:{agent.id}") for agent in agents],
    )
    return AuthzService(FakeAuthz(owner_permissions.union(extra)), mode="enforce")


async def make_direct_message(
    db: AsyncSession,
    room: Room,
    author_period: RoomMemberPeriod,
    agent_ids: Sequence[UUID],
) -> RoomMessage:
    policy = await read_admission_policy(db, room.tenant_id)
    message = RoomMessage(
        id=uuid4(),
        room_id=room.id,
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        author_user_id=author_period.user_id,
        member_period_id=author_period.id,
        thread_id=uuid4(),
        client_request_id=str(uuid4()),
        body=ROOM_ASSIGNMENT_FIXTURE_TEXT,
        target_agent_ids=sorted(str(agent_id) for agent_id in agent_ids),
        policy_version=policy.version,
        policy_semantic_digest=room_policy_semantic_digest(policy),
        detector_version=policy.detector_version,
    )
    message.body_digest = room_message_digest(message)
    db.add(message)
    await db.flush()
    return message


async def make_direct_work(db: AsyncSession, *, agent_count: int = 1) -> DirectWork:
    await seed_scope(db)
    actor = unit_context(TEST_USER_ID)
    owner = await db.get_one(User, actor.user_id)
    owner.is_super_user = False
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
    room = Room(tenant_id=actor.tenant_id, org_id=actor.org_id, user_id=actor.user_id)
    db.add(room)
    [period] = await seed_confirmed_membership(db, actor.user_id, room)
    model = await make_model(db, model_name=f"room-fixture-{room.id}")
    agents = []
    for index in range(agent_count):
        agents.append(await make_agent(db, model_id=model.id, name=f"Room participant {index}"))
    authz = direct_work_authz(room, agents)
    for agent in agents:
        await invite_agent(db, actor, room, authz, agent_id=agent.id, role="member")
    message = await make_direct_message(db, room, period, [agent.id for agent in agents])
    # The room invitation and its authorization locks precede the work command.
    await db.commit()
    return DirectWork(actor, room, tuple(agents), period, message, authz)
