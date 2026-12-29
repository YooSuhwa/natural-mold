"""Concurrent agent deliveries share one receipt, visible only in its company."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.conversation_runs.inbox import AgentInput, InboxReceipt, admit_inbox_post, list_inbox
from app.database import tenant_session
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.services.conversation_run_queue_persistence import InputSender
from tests.authz.execution_gateway_testkit import seed_graph
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.integration.test_chat_notification_outbox import _wait_for_blocker

pytestmark = pytest.mark.integration


async def test_concurrent_agent_input_has_one_visible_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        admin = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(app, expire_on_commit=False)
        try:
            async with AsyncSession(admin, expire_on_commit=False) as setup:
                owner = await seed_graph(setup)
                outsider = await seed_graph(setup)
                sending = ConversationRun(
                    id=uuid4(),
                    conversation_id=owner.conversation_ids[0],
                    agent_id=owner.agent_id,
                    user_id=owner.context.user_id,
                    org_id=owner.context.org_id,
                    tenant_id=owner.context.tenant_id,
                    source="chat",
                    run_source="CHAT",
                    status="running",
                    is_active=True,
                )
                setup.add(sending)
                await setup.commit()
            sender, target = owner.conversation_ids
            post = AgentInput(
                target,
                owner.context,
                "conversation_message",
                "Review the report",
                str(uuid4()),
                InputSender(sender, sending.id),
            )
            async with (
                tenant_session(owner.context, maker=sessions) as first,
                tenant_session(owner.context, maker=sessions) as second,
                AsyncSession(admin) as observer,
            ):
                blocker = await first.scalar(text("SELECT pg_backend_pid()"))
                waiter = await second.scalar(text("SELECT pg_backend_pid()"))
                assert blocker and waiter and blocker != waiter
                original = await admit_inbox_post(first, post)

                async def compete() -> InboxReceipt:
                    receipt = await admit_inbox_post(second, post)
                    await second.commit()
                    return receipt

                async with asyncio.TaskGroup() as group:
                    racing = group.create_task(compete())
                    await _wait_for_blocker(observer, blocker=blocker, waiter=waiter)
                    await first.commit()
                replay = racing.result()
                assert original.created and not replay.created
                assert original.queued.id == replay.queued.id
                receipt_id = original.queued.id
            async with tenant_session(owner.context, maker=sessions) as reader:
                assert [row.id for row in await list_inbox(reader, target, owner.context)] == [
                    receipt_id
                ]
            async with tenant_session(outsider.context, maker=sessions) as denied:
                assert await denied.scalar(select(ConversationRunInput.id)) is None
                with pytest.raises(HTTPException, match="not found"):
                    await list_inbox(denied, target, outsider.context)
                with pytest.raises(HTTPException) as refused:
                    await admit_inbox_post(denied, replace(post, context=outsider.context))
                assert refused.value.status_code == 404
        finally:
            await app.dispose()
            await admin.dispose()
