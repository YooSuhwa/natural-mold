"""PostgreSQL admission limits and lock order for requests between conversations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.conversation_messages import service
from app.conversation_messages.service import SendRefused, SendScope
from app.database import tenant_session
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import FEATURE_SNAPSHOT, ConversationRun
from app.models.organization import Tenant
from app.models.user import User
from tests.authz.execution_gateway_testkit import GatewayGraph, seed_graph
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as database:
        yield database


@pytest.fixture
async def rooms(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[GatewayGraph, async_sessionmaker[AsyncSession]]]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    admin = create_async_engine(async_url(lab.admin_url))
    db_engine = create_async_engine(async_url(lab.app_url))
    try:
        async with async_sessionmaker(admin, expire_on_commit=False)() as db:
            graph = await seed_graph(db, conversations=5)
            tenant = await db.get(Tenant, graph.context.tenant_id)
            assert tenant is not None
            tenant.settings = {"features": {"chat.conversation_messages": True}}
            user = await db.get(User, graph.context.user_id)
            assert user is not None
            user.preferences = {"chat.conversation_messages.receive": True}
            await db.commit()
        yield graph, async_sessionmaker(db_engine, expire_on_commit=False)
    finally:
        await admin.dispose()
        await db_engine.dispose()


async def _caller(db: AsyncSession, graph: GatewayGraph, conversation: UUID) -> SendScope:
    ctx = graph.context
    row = ConversationRun(
        conversation_id=conversation,
        agent_id=graph.agent_id,
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        source="chat",
        status="running",
        is_active=True,
        metadata_json={FEATURE_SNAPSHOT: {"chat.inbox_delivery": True}},
    )
    db.add(row)
    await db.commit()
    return SendScope(ctx, graph.agent_id, conversation, row.id)


async def test_parallel_sends_to_different_conversations_share_the_callers_limit(
    rooms: tuple[GatewayGraph, async_sessionmaker[AsyncSession]],
) -> None:
    graph, sessions = rooms
    sender, *targets = graph.conversation_ids
    async with tenant_session(graph.context, maker=sessions) as db:
        caller = await _caller(db, graph, sender)

    barrier = asyncio.Barrier(len(targets))

    async def call(target: UUID) -> bool:
        async with tenant_session(graph.context, maker=sessions) as db:
            await db.execute(text("SELECT 1"))  # Put each concurrent call on its own connection.
            await barrier.wait()
            try:
                await service.send(
                    db,
                    caller,
                    target,
                    "Please update the page.",
                    expect_reply=True,
                    tool_call_id=str(target),
                )
            except SendRefused as refused:
                assert "limit" in str(refused)
                return False
            await db.commit()
            return True

    sent = await asyncio.wait_for(asyncio.gather(*(call(t) for t in targets)), timeout=30)
    assert sum(sent) == service.MAX_SENDS_PER_RUN
    accepted = [t for t, ok in zip(targets, sent, strict=True) if ok]
    async with tenant_session(graph.context, maker=sessions) as db:
        receipt, _ = await service.send(
            db,
            caller,
            accepted[0],
            "Please update the page.",
            expect_reply=True,
            tool_call_id=str(accepted[0]),
        )
        assert not receipt.created  # Retrying the same request at capacity is safe.
        await db.commit()
        other = next(t for t in targets if t not in accepted)
        with pytest.raises(SendRefused, match="already sent"):
            await service.send(
                db,
                caller,
                other,
                "A retried call cannot change destinations.",
                expect_reply=True,
                tool_call_id=str(accepted[0]),
            )
        await db.rollback()
        events = await db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == service.SEND_ACTION,
                AuditEvent.actor_user_id == graph.context.user_id,
            )
        )
        assert len(list(events)) == len(accepted)
        # Removing a destination cascades its inbox row, but the caller already sent it.
        await db.execute(delete(Conversation).where(Conversation.id == accepted[0]))
        await db.commit()
        with pytest.raises(SendRefused, match="no longer available"):
            await service.send(
                db,
                caller,
                other,
                "Retry a deleted destination",
                expect_reply=True,
                tool_call_id=str(accepted[0]),
            )
        await db.rollback()
        with pytest.raises(SendRefused, match="limit"):
            await service.send(
                db, caller, other, "Fourth destination", expect_reply=True, tool_call_id="fourth"
            )


async def test_two_active_conversations_can_send_to_each_other(
    rooms: tuple[GatewayGraph, async_sessionmaker[AsyncSession]],
) -> None:
    graph, sessions = rooms
    a, b = graph.conversation_ids[:2]
    async with tenant_session(graph.context, maker=sessions) as db:
        first = await _caller(db, graph, a)
        second = await _caller(db, graph, b)
    barrier = asyncio.Barrier(2)

    async def send_to(scope: SendScope, target: UUID) -> str:
        async with tenant_session(scope.context, maker=sessions) as db:
            await db.execute(text("SELECT 1"))
            await barrier.wait()
            receipt, _ = await service.send(
                db,
                scope,
                target,
                "Crossing requests",
                expect_reply=True,
                tool_call_id="one",
            )
            await db.commit()
            return receipt.placement

    assert await asyncio.wait_for(
        asyncio.gather(send_to(first, b), send_to(second, a)), timeout=30
    ) == ["running", "running"]
