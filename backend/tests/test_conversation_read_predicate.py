"""``conversation_read_predicate`` against the load it stands in for.

A stream reader has the predicate evaluated in the statement that reads its events. Each
case names what ``load_private_conversation`` must decide and what the predicate must
say: the two are held to that expectation, never to each other. Where the predicate is
narrower (a background child, a published context) the reader keeps the full check.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import conversation_read_predicate, load_private_conversation
from app.authz.org_context import OrgContext
from app.authz.published_conversation import PublishedConversationContext
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import utc_now_naive
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.user import User
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import ensure_unit_scope, unit_context
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.anyio
Change = Callable[[AsyncSession, Conversation], Awaitable[None]]


async def _seed(db: AsyncSession) -> Conversation:
    conversation = await seed_conversation(db)
    await ensure_unit_scope(db, CurrentUser(id=TEST_USER_ID, email="m@test.dev", name="M"))
    await db.commit()
    return conversation


async def _loads(conversation: Conversation, context: OrgContext) -> bool:
    async with TestSession() as db:
        try:
            return await load_private_conversation(db, conversation.id, context) is not None
        except AppError:
            return False


async def _granted(conversation: Conversation, context: OrgContext) -> bool:
    predicate = conversation_read_predicate(conversation.id, context)
    assert predicate is not None
    async with TestSession() as db:
        return bool(await db.scalar(select(predicate)))


async def _deactivate(db: AsyncSession, conversation: Conversation) -> None:
    owner = await db.get(User, conversation.user_id)
    assert owner is not None
    owner.is_active = False


async def _suspend_org_membership(db: AsyncSession, conversation: Conversation) -> None:
    member = await db.get(OrganizationMember, (conversation.org_id, conversation.user_id))
    assert member is not None
    member.status = "suspended"


async def _suspend_company_membership(db: AsyncSession, conversation: Conversation) -> None:
    member = await db.get(TenantMember, (conversation.tenant_id, conversation.user_id))
    assert member is not None
    member.status = "suspended"


async def _archive_org(db: AsyncSession, conversation: Conversation) -> None:
    organization = await db.get(Organization, conversation.org_id)
    assert organization is not None
    organization.status, organization.archived_at = "archived", utc_now_naive()


async def _suspend_company(db: AsyncSession, conversation: Conversation) -> None:
    tenant = await db.get(Tenant, conversation.tenant_id)
    assert tenant is not None
    tenant.status = "suspended"


async def _delete(db: AsyncSession, conversation: Conversation) -> None:
    stored = await db.get(Conversation, conversation.id)
    assert stored is not None
    await db.delete(stored)


CASES: list[tuple[str, Change]] = [
    ("owner deactivated", _deactivate),
    ("organization membership suspended", _suspend_org_membership),
    ("company membership suspended", _suspend_company_membership),
    ("organization archived", _archive_org),
    ("company suspended", _suspend_company),
    ("conversation deleted", _delete),
]


@pytest.mark.parametrize("change", [case[1] for case in CASES], ids=[c[0] for c in CASES])
async def test_the_predicate_is_false_where_the_load_refuses(
    db: AsyncSession, change: Change
) -> None:
    conversation = await _seed(db)
    context = unit_context(TEST_USER_ID)

    assert await _loads(conversation, context) is True
    assert await _granted(conversation, context) is True

    async with TestSession() as tx:
        await change(tx, conversation)
        await tx.commit()

    assert await _loads(conversation, context) is False
    assert await _granted(conversation, context) is False


async def test_another_member_of_the_organization_cannot_read_it(db: AsyncSession) -> None:
    conversation = await _seed(db)
    async with TestSession() as tx:
        other = User(email="other@test.dev", name="Other", hashed_password="h", is_active=True)
        tx.add(other)
        await tx.flush()
        await ensure_unit_scope(tx, CurrentUser(id=other.id, email=other.email, name=other.name))
        await tx.commit()
        context = unit_context(other.id)

    assert await _loads(conversation, context) is False
    assert await _granted(conversation, context) is False


async def test_a_background_child_is_left_to_the_full_check(db: AsyncSession) -> None:
    conversation = await _seed(db)
    async with TestSession() as tx:
        stored = await tx.get(Conversation, conversation.id)
        assert stored is not None
        stored.source = INDEPENDENT_JOB_SOURCE
        await tx.commit()

    # Never true for a child: its live delegation is not something the predicate reads.
    assert await _granted(conversation, unit_context(TEST_USER_ID)) is False


async def test_a_published_context_has_no_predicate(db: AsyncSession) -> None:
    conversation = await _seed(db)
    base = unit_context(TEST_USER_ID)
    published = PublishedConversationContext(
        org_id=base.org_id,
        tenant_id=base.tenant_id,
        user_id=base.user_id,
        published_conversation_id=conversation.id,
    )

    assert conversation_read_predicate(conversation.id, published) is None
