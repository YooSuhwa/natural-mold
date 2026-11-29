"""A delayed cross-conversation reply belongs to the physical run that answered it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime import checkpointer
from app.config import settings
from app.conversation_messages import service
from app.conversation_runs.inbox import InboxClosed
from app.database import tenant_session
from app.models.audit_event import AuditEvent
from app.models.conversation_run import FEATURE_SNAPSHOT, ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_steer_rollover import reconcile_terminal_steers
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from tests.authz.execution_gateway_testkit import GatewayGraph
from tests.authz.i06_rls_lab import RlsLab
from tests.integration.test_conversation_message_sends import _caller
from tests.integration.test_conversation_message_sends import lab as lab
from tests.integration.test_conversation_message_sends import rooms as rooms

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _save_answer(
    saver: AsyncPostgresSaver, room: UUID, run_id: UUID, tenant_id: UUID, text: str
) -> None:
    cp = empty_checkpoint()
    cp["channel_values"] = {"messages": [AIMessage(content=text)]}
    cp["channel_versions"] = {"messages": cp["id"]}
    await saver.aput(
        {
            "configurable": {
                "thread_id": str(room),
                "checkpoint_ns": "",
                "moldy_run_id": str(run_id),
                CHECKPOINT_TENANT_KEY: str(tenant_id),
            },
        },
        cp,
        {"source": "loop", "step": 1},
        {"messages": cp["id"]},
    )


@pytest.mark.parametrize("resumes", [1, 34])
async def test_concurrent_recovery_answers_two_senders_from_their_own_run(
    resumes: int,
    lab: RlsLab,
    rooms: tuple[GatewayGraph, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, object], None],
) -> None:
    graph, sessions = rooms
    ctx = graph.context
    target, first, second = graph.conversation_ids[:3]
    monkeypatch.setattr(service, "async_session", sessions)
    async with tenant_session(ctx, maker=sessions) as db:
        senders = [await _caller(db, graph, room) for room in (first, second)]
        queued, _ = await service.send(
            db, senders[0], target, "Update the file", expect_reply=True, tool_call_id="one"
        )
        await db.commit()
        owner = await _caller(db, graph, target)
        queued.queued.status, queued.queued.run_id = "claimed", owner.run_id
        await db.commit()
        running, _ = await service.send(
            db, senders[1], target, "Send me its revision", expect_reply=True, tool_call_id="two"
        )
        running.given.status, running.given.applied_at = "applied", utc_now_naive()
        root = await db.get(ConversationRun, owner.run_id)
        assert root is not None
        root.status, root.is_active = "interrupted", False
        parent = root.id
        # A real approval can recur. A depth guard that silently loses the first request
        # leaves the result outstanding forever once the user reaches the 33rd decision.
        for depth in range(resumes):
            run = ConversationRun(
                conversation_id=target,
                user_id=ctx.user_id,
                org_id=ctx.org_id,
                tenant_id=ctx.tenant_id,
                agent_id=graph.agent_id,
                source="resume",
                parent_run_id=parent,
                status="interrupted" if depth + 1 < resumes else "completed",
                is_active=False,
                metadata_json={FEATURE_SNAPSHOT: {"chat.inbox_delivery": True}},
            )
            db.add(run)
            await db.flush()
            parent = run.id
        await db.commit()
        request_ids = [queued.queued.id, running.given.id]
    conninfo = lab.admin_url.set(drivername="postgresql").render_as_string(hide_password=False)
    async with AsyncPostgresSaver.from_conn_string(conninfo) as saver:
        await saver.setup()
        monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
        await _save_answer(saver, target, parent, ctx.tenant_id, "Original revision")
        await _save_answer(saver, target, uuid4(), ctx.tenant_id, "Unrelated newer answer")
        await asyncio.wait_for(
            asyncio.gather(service.recover_replies(), service.recover_replies()), 20
        )
        await service.recover_replies()
    async with tenant_session(ctx, maker=sessions) as db:
        replies = list(
            await db.scalars(
                select(ConversationRunSteer).where(
                    ConversationRunSteer.source == "conversation_reply",
                    ConversationRunSteer.conversation_id.in_([first, second]),
                )
            )
        )
        assert len(replies) == 2
        assert {reply.conversation_id for reply in replies} == {first, second}
        assert {reply.delivery_key for reply in replies} == {str(i) for i in request_ids}
        assert all(
            reply.sender_run_id == parent and "Original revision" in reply.text for reply in replies
        )
        assert all("Unrelated newer answer" not in reply.text for reply in replies)
        first_request = await db.get(ConversationRunInput, request_ids[0])
        assert first_request is not None and first_request.reply_state == "sent"
        second_request = await db.get(ConversationRunSteer, request_ids[1])
        assert second_request is not None and second_request.reply_state == "sent"
        actions = list(
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.owner_user_id == ctx.user_id,
                    AuditEvent.action.in_([service.SEND_ACTION, service.REPLY_ACTION]),
                )
            )
        )
        assert sorted(a.action for a in actions) == sorted(
            [service.SEND_ACTION, service.REPLY_ACTION] * 2
        )
        record_property(
            "delivery",
            json.dumps(
                {
                    "room": str(target),
                    "run": str(parent),
                    "resumes": resumes,
                    "requests": list(map(str, request_ids)),
                    "replies": [str(r.id) for r in replies],
                    "audits": [str(a.id) for a in actions],
                }
            ),
        )


async def test_rolled_request_is_recovered_after_the_inbox_reopens(
    rooms: tuple[GatewayGraph, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, object], None],
) -> None:
    graph, sessions = rooms
    ctx = graph.context
    target, sender, still_running = graph.conversation_ids[:3]
    monkeypatch.setattr(service, "async_session", sessions)
    monkeypatch.setattr(service, "_RECOVERY_BATCH", 1)
    monkeypatch.setattr(service, "_scan_after", None)
    async with tenant_session(ctx, maker=sessions) as db:
        caller = await _caller(db, graph, sender)
        predecessor = await _caller(db, graph, target)
        await _caller(db, graph, still_running)
        live, _ = await service.send(
            db, caller, still_running, "Also still processing", expect_reply=True, tool_call_id="a"
        )
        live.given.status, live.given.applied_at = "applied", utc_now_naive()
        await db.commit()
        receipt, _ = await service.send(
            db, caller, target, "Arrived at the final token", expect_reply=True, tool_call_id="b"
        )
        request = receipt.given
        previous = await db.get(ConversationRun, predecessor.run_id)
        assert previous is not None
        previous.status, previous.is_active = "completed", False
        await db.commit()
        await reconcile_terminal_steers(db, conversation_id=target, run_id=previous.id, context=ctx)
        await db.commit()
        assert request.status == "queued"
        assert request.queued_input_id is not None
        claimed = await claim_next_input(db, conversation_id=target, context=ctx)
        assert claimed is not None and claimed.input.id == request.queued_input_id
        claimed.run.status, claimed.run.is_active, claimed.run.error_code = (
            "failed",
            False,
            "aborted",
        )
        await db.commit()
        answered, request_id = claimed.run.id, request.id

    with monkeypatch.context() as closed:
        closed.setattr(settings, "inbox_agent_sources_enabled", False)
        with pytest.raises(InboxClosed):
            await service.reply_for_run(answered, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        pending = await db.get(ConversationRunSteer, request_id)
        assert pending is not None and pending.reply_state == "expected"

    await service.recover_replies()
    await service.recover_replies()
    async with tenant_session(ctx, maker=sessions) as db:
        reply = (
            await db.scalars(
                select(ConversationRunSteer).where(
                    ConversationRunSteer.conversation_id == sender,
                    ConversationRunSteer.source == "conversation_reply",
                )
            )
        ).one()
        assert reply.delivery_key == str(request_id)
        assert reply.sender_run_id == answered
        assert "aborted" in reply.text
        pending = await db.get(ConversationRunSteer, live.given.id)
        assert pending is not None and pending.reply_state == "expected"
        record_property(
            "rolled",
            json.dumps(
                {
                    "request": str(request_id),
                    "reply": str(reply.id),
                    "run": str(answered),
                    "active_request": str(live.given.id),
                }
            ),
        )
