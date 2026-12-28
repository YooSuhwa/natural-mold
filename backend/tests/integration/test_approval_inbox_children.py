"""Approval inbox and expiry responses resume just the selected deepagents task."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.approvals import inbox, service
from app.models import ApprovalGrant, ApprovalRequest, Notification
from app.services.conversation_run_service import create_run, transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.approval_parallel_chat import ParallelChat, parallel_chat
from tests.integration.test_chat_steer_concurrency import active_chat
from tests.integration.test_conversation_queue_concurrency import _seed_conversation
from tests.integration.test_prepared_checkpoint_pg import pg_saver

__all__ = ["active_chat", "parallel_chat", "pg_saver"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("decision", ["approve", "edit", "reject"])
async def test_masked_events_can_be_answered(parallel_chat: ParallelChat, decision: str) -> None:
    chat = parallel_chat
    [row] = await chat.start(1)
    assert row.actions[0]["args"]["token"] == "<redacted>"
    result = await chat.decide(row, decision)
    assert result.status_code == 200, result.text
    await chat.resume()
    expected = (
        [] if decision == "reject" else [("private-0", "new-0" if decision == "edit" else "0")]
    )
    assert chat.effects == expected
    assert await chat.audit() == [row.interrupt_id]


@pytest.mark.parametrize("events", [False, True])
@pytest.mark.parametrize("other_first", [False, True])
@pytest.mark.parametrize("decision", ["approve", "edit", "reject"])
async def test_each_child_waits_for_its_own_decision(
    parallel_chat: ParallelChat, events: bool, other_first: bool, decision: str
) -> None:
    chat = parallel_chat
    rows = await chat.start(2, events=events)
    if other_first:
        rows.reverse()
    effects = []
    for index, row in enumerate(rows):
        args = row.actions[0]["args"]
        assert args["api_key"] == "<redacted>"
        result = await chat.decide(row, decision)
        assert result.status_code == 200, result.text
        resumed_id = await chat.resume()
        if decision != "reject":
            text = args["text"]
            effects.append((f"private-{text}", f"new-{text}" if decision == "edit" else text))
        assert chat.effects == effects
        all_rows = await chat.rows()
        assert {(r.id, r.expires_at) for r in all_rows} == {(r.id, r.expires_at) for r in rows}
        async with chat.chat.sessions() as db:
            grants = {
                grant.approval_request_id: grant
                for grant in await db.scalars(
                    select(ApprovalGrant).where(
                        ApprovalGrant.approval_request_id.in_([item.id for item in rows])
                    )
                )
            }
        assert all(grants[item.id].run_id == item.run_id for item in all_rows)
        assert all(grants[item.id].status == "pending" for item in rows[index + 1 :])
        reviewed = grants[row.id]
        assert reviewed.tool_call_id == "note-" + args["text"]
        if decision == "reject":
            assert reviewed.status == "rejected" and not reviewed.consumed_run_id
        else:
            assert reviewed.status == "consumed" and reviewed.consumed_run_id == resumed_id
        listed = await chat.chat.client.get("/api/approvals")
        assert listed.status_code == 200 and "private-" not in listed.text
        assert [item["id"] for item in listed.json()["items"]] == [
            str(remaining.id) for remaining in rows[index + 1 :]
        ]
    assert await chat.audit() == [row.interrupt_id for row in rows]


async def test_second_decision_waits_for_the_active_run(parallel_chat: ParallelChat) -> None:
    chat = parallel_chat
    first, second = await chat.start(2, events=False)
    result = await chat.decide(first, "approve")
    assert result.status_code == 200, result.text
    busy = await chat.decide(second, "reject")
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "approval_busy"
    assert [r.id for r in await chat.rows() if r.status == "pending"] == [second.id]
    await chat.resume()
    retried = await chat.decide(second, "reject")
    assert retried.status_code == 200, retried.text
    await chat.resume()
    text = first.actions[0]["args"]["text"]
    assert chat.effects == [(f"private-{text}", text)]


async def _past(chat: ParallelChat, *rows: ApprovalRequest) -> None:
    stamp = service.now() - timedelta(minutes=1)
    async with chat.chat.sessions() as db:
        for row in rows:
            row.expires_at = stamp
            await db.execute(
                update(ApprovalRequest).where(ApprovalRequest.id == row.id).values(expires_at=stamp)
            )
        await db.commit()


async def test_expiry_defers_busy_then_uses_the_same_request_before_recording(
    parallel_chat: ParallelChat,
) -> None:
    chat = parallel_chat
    rows = await chat.start(2)
    await _past(chat, *rows)
    assert await inbox.expire_due() == 1
    assert sorted(r.status for r in await chat.rows()) == ["expired", "pending"]
    assert len(await chat.expired_notices()) == 1
    assert await inbox.expire_due() == 0
    await chat.resume(record=False)
    assert await inbox.expire_due() == 1
    await chat.resume()
    actual = await chat.rows()
    assert {(r.id, service.aware(r.expires_at), r.status) for r in actual} == {
        (r.id, service.aware(r.expires_at), "expired") for r in rows
    }
    notices = await chat.expired_notices()
    assert len(notices) == 2 and set(notices) == {row.id for row in rows}
    assert chat.effects == []


@pytest.mark.parametrize("expiry", [False, True])
async def test_a_second_answer_before_recording_also_carries_the_third_request(
    parallel_chat: ParallelChat, expiry: bool
) -> None:
    chat = parallel_chat
    first, second, third = await chat.start(3)
    assert (await chat.decide(first, "approve")).status_code == 200
    resumed = await chat.resume(record=False)
    if expiry:
        await _past(chat, second)
        assert await inbox.expire_due() == 1
        assert await chat.expired_notices() == [second.id]
    else:
        result = await chat.decide(second, "reject")
        assert result.status_code == 200, result.text
    before = {row.id: row for row in await chat.rows()}
    assert before[second.id].run_id == before[third.id].run_id == resumed
    assert service.aware(before[second.id].expires_at) == service.aware(second.expires_at)
    latest = await chat.resume()
    remaining = [r for r in await chat.rows() if r.status == "pending"]
    assert [(r.id, r.expires_at, r.run_id) for r in remaining] == [
        (third.id, third.expires_at, latest)
    ]
    assert (await chat.decide(third, "approve")).status_code == 200
    await chat.resume()
    assert [text for _, text in chat.effects] == [
        first.actions[0]["args"]["text"],
        third.actions[0]["args"]["text"],
    ]


async def test_busy_first_page_does_not_delay_another_conversation(
    parallel_chat: ParallelChat,
) -> None:
    chat = parallel_chat
    [actionable] = await chat.start(1)
    await _past(chat, actionable)
    sessions = chat.chat.sessions
    owner, agent_id, conversation_id = await _seed_conversation(sessions)
    ctx = unit_context(owner)
    approval = {
        "action_requests": [{"name": "send_note", "args": {"text": "busy"}}],
        "review_configs": [{"action_name": "send_note", "allowed_decisions": ["reject"]}],
    }
    async with sessions() as db:
        parent = await create_run(
            db,
            conversation_id=conversation_id,
            agent_id=agent_id,
            context=ctx,
            source="chat",
            input_preview=None,
        )
        await transition_run(db, parent, "running", worker_instance_id="approval-test")
        await transition_run(db, parent, "interrupted", interrupt_id="answered")
        busy = await service.record_pending(
            db,
            parent,
            [service.PendingInterrupt(str(i), approval) for i in range(100)],
            origin=service.RunOrigin("Busy agent"),
        )
        stamp = actionable.expires_at - timedelta(minutes=1)
        for row in busy:
            row.expires_at = stamp
        await db.commit()
        await create_run(
            db,
            conversation_id=conversation_id,
            agent_id=agent_id,
            context=ctx,
            source="resume",
            input_preview=None,
            parent_run_id=parent.id,
            interrupt_id="answered",
        )
        await db.commit()
    try:
        assert await inbox.expire_due() == 1
        assert await chat.expired_notices() == [actionable.id]
        [expired] = await chat.rows()
        assert expired.status == "expired"
        async with sessions() as db:
            pending = await service.pending_for_run(db, parent.id)
            assert len(pending) == 100
            assert all(service.aware(r.expires_at) == stamp for r in pending)
            assert not await db.scalar(
                select(Notification.id).where(
                    Notification.user_id == owner, Notification.kind == "approval.decided"
                )
            )
        await chat.resume()
        assert chat.effects == []
    finally:
        async with sessions() as db:
            await db.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.run_id == parent.id, ApprovalRequest.status == "pending")
                .values(expires_at=service.now() + timedelta(days=1))
            )
            await db.commit()
