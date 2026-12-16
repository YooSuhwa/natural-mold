"""The cleanup's checks read each wait's own rows (2-5 "정리").

One statement checks every wait. The actor check counts a wait's user as current exactly
when ``private_actor_is_current`` does for that user, organization and company, also when
another member of the same organization or company is current. The web chat protection
reads the wait's own input, conversation and company, and a run follows the failed one
only in the wait's own conversation and after the wait's own source run.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.private_actor import (
    PrivateResourceActor,
    private_actor_current_rows,
    private_actor_is_current,
)
from app.models.agent import AGENT_RUNTIME_PROFILE_SKILL_BUILDER, Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services import tool_connection_wait_cleanup as cleanup
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_api_p8 import _input, _wait

pytestmark = pytest.mark.asyncio

Actors = list[tuple[PrivateResourceActor, bool]]


async def _company(db: AsyncSession, status: str = "active") -> UUID:
    tenant_id = uuid4()
    db.add(
        Tenant(
            id=tenant_id,
            name="Company",
            slug=f"company-{tenant_id.hex}",
            secrets_namespace=f"tenants/{tenant_id}",
            status=status,
        )
    )
    await db.flush()
    return tenant_id


async def _organization(db: AsyncSession, tenant_id: UUID, status: str = "active") -> UUID:
    org_id = uuid4()
    db.add(
        Organization(
            id=org_id, tenant_id=tenant_id, name="Team", slug=f"team-{org_id.hex}", status=status
        )
    )
    await db.flush()
    return org_id


async def _user(db: AsyncSession, *, active: bool = True) -> UUID:
    user_id = uuid4()
    db.add(
        User(id=user_id, email=f"member-{user_id.hex}@test.local", name="Member", is_active=active)
    )
    await db.flush()
    return user_id


async def _join(
    db: AsyncSession,
    user_id: UUID,
    org_id: UUID,
    tenant_id: UUID,
    *,
    company: str | None = "active",
    organization: str | None = "active",
) -> None:
    """The user's company and organization memberships; ``None`` leaves one out."""
    if company is not None:
        db.add(TenantMember(tenant_id=tenant_id, user_id=user_id, status=company))
    if organization is not None:
        db.add(
            OrganizationMember(
                org_id=org_id, tenant_id=tenant_id, user_id=user_id, status=organization
            )
        )
    await db.flush()


async def _member(
    db: AsyncSession,
    *,
    company: str = "active",
    organization: str = "active",
    active: bool = True,
    company_membership: str | None = "active",
    organization_membership: str | None = "active",
    current: bool = False,
) -> Actors:
    tenant_id = await _company(db, company)
    org_id = await _organization(db, tenant_id, organization)
    user_id = await _user(db, active=active)
    await _join(
        db,
        user_id,
        org_id,
        tenant_id,
        company=company_membership,
        organization=organization_membership,
    )
    return [(PrivateResourceActor(user_id, org_id, tenant_id), current)]


async def _organization_of_another_company(db: AsyncSession) -> Actors:
    """A member of two companies and of an organization in each."""
    home, other = await _company(db), await _company(db)
    home_org, other_org = await _organization(db, home), await _organization(db, other)
    user_id = await _user(db)
    await _join(db, user_id, home_org, home)
    await _join(db, user_id, other_org, other)
    return [
        (PrivateResourceActor(user_id, other_org, home), False),
        (PrivateResourceActor(user_id, home_org, home), True),
        (PrivateResourceActor(user_id, other_org, other), True),
    ]


async def _another_member(
    db: AsyncSession,
    *,
    active: bool = True,
    company_membership: str | None = "active",
    organization_membership: str | None = "active",
) -> Actors:
    """Another user is a current member of the organization and the company."""
    tenant_id = await _company(db)
    org_id = await _organization(db, tenant_id)
    user_id = await _user(db, active=active)
    other_id = await _user(db)
    await _join(
        db,
        user_id,
        org_id,
        tenant_id,
        company=company_membership,
        organization=organization_membership,
    )
    await _join(db, other_id, org_id, tenant_id)
    return [
        (PrivateResourceActor(user_id, org_id, tenant_id), False),
        (PrivateResourceActor(other_id, org_id, tenant_id), True),
    ]


_ACTOR_CASES: dict[str, Callable[[AsyncSession], Awaitable[Actors]]] = {
    "everything current": partial(_member, current=True),
    "organization membership suspended": partial(_member, organization_membership="suspended"),
    "organization membership removed": partial(_member, organization_membership="removed"),
    "no organization membership": partial(_member, organization_membership=None),
    "company membership suspended": partial(_member, company_membership="suspended"),
    "no company membership": partial(_member, company_membership=None),
    "user inactive": partial(_member, active=False),
    "organization suspended": partial(_member, organization="suspended"),
    "company suspended": partial(_member, company="suspended"),
    "organization of another company": _organization_of_another_company,
    "only another user is in the company": partial(_another_member, company_membership=None),
    "only another user is in the organization": partial(
        _another_member, organization_membership=None
    ),
    "only another user is active": partial(_another_member, active=False),
}


async def _waits_of(
    db: AsyncSession, actors: Actors
) -> dict[UUID, tuple[PrivateResourceActor, bool]]:
    waits: dict[UUID, tuple[PrivateResourceActor, bool]] = {}
    for actor, current in actors:
        wait = ToolConnectionWait(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            user_id=actor.user_id,
            conversation_id=uuid4(),
            agent_id=uuid4(),
            target_kind="input",
            input_id=uuid4(),
            requirements=[],
            status="waiting",
        )
        db.add(wait)
        await db.flush()
        waits[wait.id] = (actor, current)
    await db.commit()
    return waits


@pytest.mark.parametrize("case", list(_ACTOR_CASES.values()), ids=list(_ACTOR_CASES))
async def test_a_wait_counts_its_actor_as_the_check_of_that_one_actor_does(
    db: AsyncSession, case: Callable[[AsyncSession], Awaitable[Actors]]
) -> None:
    waits = await _waits_of(db, await case(db))

    current = set(
        await db.scalars(
            select(ToolConnectionWait.id).where(private_actor_current_rows(ToolConnectionWait))
        )
    )

    assert current == {wait_id for wait_id, (_, expected) in waits.items() if expected}
    for wait_id, (actor, _) in waits.items():
        assert await private_actor_is_current(db, actor) is (wait_id in current)


async def test_the_actor_check_reads_each_table_on_its_own() -> None:
    """Each table of the actor check is an EXISTS of its own on the wait's own ids, so no
    plan pairs the rows of two tables, also when PostgreSQL runs a check once for all waits
    with stale statistics: memberships tied only to each other were still paired then."""
    statement = select(ToolConnectionWait.id).where(private_actor_current_rows(ToolConnectionWait))
    checked = re.findall(r"EXISTS \(SELECT \*\s+FROM (\S+)\s+WHERE", str(statement.compile()))
    assert sorted(checked) == [
        "organization_members",
        "organizations",
        "tenant_members",
        "tenants",
        "users",
    ]


async def test_every_check_of_the_cleanup_reads_one_table_but_the_run_order() -> None:
    """Every EXISTS of the cleanup reads one table on the wait's own ids, so no plan
    compares the rows of two tables, also when PostgreSQL runs a check once for all waits
    with a nested loop: chat inputs were compared with every agent then. The run order
    alone reads the failed run with the later runs of its chat, and it compares with the
    wait's own source run id, which keeps that check per wait."""
    statement = select(ToolConnectionWait.id).where(
        cleanup.cleanup_due(utc_now_naive(), "postgresql")
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))
    checked = re.findall(r"EXISTS \(SELECT \*\s+FROM (.+?)\s+WHERE", sql, re.S)

    assert [found for found in checked if "," in found] == [
        "conversation_runs AS conversation_runs_1, conversation_runs AS conversation_runs_2"
    ]
    assert "agents" in checked


async def _candidates(db: AsyncSession) -> set[UUID]:
    return {found.id for found in await cleanup.cleanup_candidates(db, TEST_TENANT_ID)}


async def _publish(db: AsyncSession, tenant_id: UUID = TEST_TENANT_ID) -> None:
    tenant = await db.get_one(Tenant, tenant_id)
    tenant.settings = {**(tenant.settings or {}), WEB_PUBLISHED_KEY: True}
    await db.commit()


async def _web_chat_wait(db: AsyncSession) -> tuple[UUID, UUID, UUID]:
    """A waiting input wait of a standard web chat; the company has not published."""
    conversation_id = await seed_conversation_with_agent()
    sent = await _input(db, conversation_id)
    wait = await _wait(db, conversation_id, input_id=sent.id, status="waiting")
    return conversation_id, sent.id, wait.id


async def _input_source(db: AsyncSession, input_id: UUID, source: str) -> None:
    queued = await db.get_one(ConversationRunInput, input_id)
    queued.source = source
    await db.commit()


async def _conversation_source(db: AsyncSession, conversation_id: UUID, source: str) -> None:
    conversation = await db.get_one(Conversation, conversation_id)
    conversation.source = source
    await db.commit()


async def _builder_agent(db: AsyncSession, conversation_id: UUID) -> None:
    conversation = await db.get_one(Conversation, conversation_id)
    agent = await db.get_one(Agent, conversation.agent_id)
    agent.runtime_profile = AGENT_RUNTIME_PROFILE_SKILL_BUILDER
    await db.commit()


async def test_a_standard_web_chat_of_a_published_company_is_protected(db: AsyncSession) -> None:
    _, _, wait_id = await _web_chat_wait(db)
    await _publish(db)

    assert await _candidates(db) == {wait_id}


async def test_a_company_that_has_not_published_is_not_protected(db: AsyncSession) -> None:
    await _web_chat_wait(db)
    other = await _company(db)
    await db.commit()
    await _publish(db, other)

    assert await _candidates(db) == set()


async def test_only_the_waits_own_input_decides_that_it_came_from_the_chat(
    db: AsyncSession,
) -> None:
    conversation_id, input_id, _ = await _web_chat_wait(db)
    await _input_source(db, input_id, "api")
    await _input(db, conversation_id)
    await _publish(db)

    assert await _candidates(db) == set()


async def test_only_the_waits_own_conversation_decides_that_it_is_a_web_chat(
    db: AsyncSession,
) -> None:
    conversation_id, _, _ = await _web_chat_wait(db)
    await _conversation_source(db, conversation_id, "api")
    _, _, other = await _web_chat_wait(db)
    await _publish(db)

    assert await _candidates(db) == {other}


async def test_only_the_waits_own_agent_decides_that_it_is_a_standard_chat(
    db: AsyncSession,
) -> None:
    conversation_id, _, _ = await _web_chat_wait(db)
    await _builder_agent(db, conversation_id)
    _, _, other = await _web_chat_wait(db)
    await _publish(db)

    assert await _candidates(db) == {other}


async def _run(db: AsyncSession, conversation_id: UUID, at: datetime, run_id: UUID) -> UUID:
    conversation = await db.get_one(Conversation, conversation_id)
    run = ConversationRun(
        id=run_id,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        source="chat",
        status="failed",
        created_at=at,
    )
    db.add(run)
    await db.commit()
    return run.id


_AT = utc_now_naive() - timedelta(hours=1)
_SOURCE_RUN = UUID("7f000000-0000-4000-8000-000000000000")


@pytest.mark.parametrize(
    ("later", "same_conversation", "followed"),
    [
        (timedelta(seconds=1), True, True),
        (timedelta(0), True, None),
        (-timedelta(seconds=1), True, False),
        (timedelta(seconds=1), False, False),
        (None, True, False),
    ],
    ids=[
        "a later run",
        "a run at the same time",
        "an earlier run",
        "a later run of another chat",
        "the failed run alone",
    ],
)
@pytest.mark.parametrize("larger_id", [True, False], ids=["larger id", "smaller id"])
async def test_a_retry_wait_is_followed_by_a_later_run_of_its_own_chat(
    db: AsyncSession,
    later: timedelta | None,
    same_conversation: bool,
    followed: bool | None,
    larger_id: bool,
) -> None:
    """A run at the same time follows the failed one when its id is larger."""
    conversation_id = await seed_conversation_with_agent()
    source_run = await _run(db, conversation_id, _AT, _SOURCE_RUN)
    retried = await _input(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        kind="retry",
        input_id=retried.id,
        source_run_id=source_run,
        status="waiting",
    )
    wait_id = wait.id
    if later is not None:
        chat = conversation_id if same_conversation else await seed_conversation_with_agent()
        newer = UUID(int=_SOURCE_RUN.int + (1 if larger_id else -1))
        await _run(db, chat, _AT + later, newer)

    expected = larger_id if followed is None else followed
    assert await _candidates(db) == ({wait_id} if expected else set())
