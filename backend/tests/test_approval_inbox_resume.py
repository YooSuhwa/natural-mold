from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.types import Interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_pending_inputs import interrupt_payloads_from_checkpointer
from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.protocol_persistence import persistable_protocol_event
from app.approvals import inbox, service
from app.models import ApprovalRequest, AuditEvent, ConversationRun
from app.models.message_event import MessageEvent
from app.schemas.conversation_resume import InputRespondEntry, InputRespondParams
from app.services.conversation_resume_checkpoint_args import restore_redacted_resume_payload
from app.services.conversation_resume_types import ThreadInterrupt
from app.services.conversation_resume_validation import (
    build_resume_payload,
    validate_resume_payload,
)
from app.services.conversation_run_service import transition_run
from tests.authz.g03_support import seed_conversation, seed_interrupted
from tests.authz.unit_scope_fixture import unit_context
from tests.test_approval_inbox import _started, _url
from tests.test_child_checkpoint_selection import Checkpoints


def _payload(ident: str) -> dict[str, Any]:
    return {
        "action_requests": [
            {
                "name": "send_note",
                "tool_call_id": f"call-{ident}",
                "args": {"token": f"original-{ident}", "text": ident},
            }
        ],
        "review_configs": [
            {"action_name": "send_note", "allowed_decisions": ["approve", "edit", "reject"]}
        ],
    }


def _event(run: ConversationRun, ident: str, index: int) -> dict[str, Any]:
    return persistable_protocol_event(
        stored_protocol_event(
            run_id=str(run.id),
            thread_id=str(run.conversation_id),
            seq=index,
            method="input.requested",
            data={"interrupt_id": ident, "payload": _payload(ident)},
        )
    )


async def _waiting(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *ids: str,
) -> tuple[Checkpoints, list[ApprovalRequest]]:
    conversation = await seed_conversation(db)
    run_id = await seed_interrupted(db, conversation, iid=ids[0])
    run = await db.get_one(ConversationRun, run_id)
    run.run_source = "CHAT"
    history = (
        await db.scalars(select(MessageEvent).where(MessageEvent.assistant_msg_id == str(run_id)))
    ).one()
    history.events = [_event(run, ident, index) for index, ident in enumerate(ids, 1)]
    assert "<redacted>" in str(history.events) and "original-" not in str(history.events)
    saved = Checkpoints(str(conversation.id))
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saved)
    saved.save(
        "", "root", tasks={ident: Interrupt(id=ident, value=_payload(ident)) for ident in ids}
    )
    rows = await service.record_pending(
        db,
        run,
        [service.PendingInterrupt(ident, _payload(ident)) for ident in ids],
        origin=service.RunOrigin("Notes"),
    )
    await db.commit()
    return saved, rows


@pytest.mark.parametrize("choice", ["approve", "edit", "reject"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("recorded", [False, True])
async def test_masked_siblings_resume_by_the_answered_id_and_keep_the_original_deadline(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    choice: str,
    reverse: bool,
    recorded: bool,
) -> None:
    saved, rows = await _waiting(db, monkeypatch, "left", "right")
    first, second = reversed(rows) if reverse else rows
    deadline = service.aware(second.expires_at)
    starts = _started(monkeypatch)
    decision: dict[str, Any] = {"type": choice}
    if choice == "edit":
        decision["edited_action"] = {"args": {"text": "edited", "token": "<redacted>"}}
    response = await client.post(_url(first), json={"decisions": [decision]})
    assert response.status_code == 200, response.text
    assert "original-" not in response.text
    [accepted] = starts
    answer = accepted["input_payload"]
    assert answer.keys() == {first.interrupt_id}
    [delivered] = answer[first.interrupt_id]["decisions"]
    assert delivered["type"] == choice
    if choice == "edit":
        assert delivered["edited_action"]["args"] == {
            "text": "edited",
            "token": f"original-{first.interrupt_id}",
        }
    audit = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.target_id == saved.thread,
                AuditEvent.action == "conversation.message_resume",
            )
        )
    ).one()
    assert (audit.event_metadata or {})["interrupt_id"] == first.interrupt_id
    assert "original-" not in str(audit.event_metadata)

    pending = {"decisions": [{"type": "approve"}]}
    busy = await client.post(_url(second), json=pending)
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "approval_busy")
    await db.refresh(second)
    assert second.status == "pending" and service.aware(second.expires_at) == deadline
    saved.frames[""].pending_writes.append((first.interrupt_id, "__return__", {"done": True}))
    remaining = await interrupt_payloads_from_checkpointer(
        {"configurable": {"thread_id": saved.thread}},
        lambda: saved,
    )
    assert [item["interrupt_id"] for item in remaining] == [second.interrupt_id]
    child = await db.get_one(ConversationRun, accepted["run_id"], with_for_update=True)
    await transition_run(db, child, "running", worker_instance_id="inbox-test")
    await transition_run(db, child, "interrupted", interrupt_id=second.interrupt_id)
    if recorded:
        db.add(
            MessageEvent(
                conversation_id=child.conversation_id,
                assistant_msg_id=str(child.id),
                events=[_event(child, second.interrupt_id, 1)],
            )
        )
    await db.commit()
    saved.unavailable = True
    blocked = await client.post(_url(second), json=pending)
    assert (
        blocked.status_code == 503
        and blocked.json()["error"]["code"] == "approval_check_unavailable"
    )
    await db.refresh(second)
    assert second.status == "pending" and second.run_id == child.parent_run_id
    assert service.aware(second.expires_at) == deadline
    saved.unavailable = False
    listed = await client.get("/api/approvals")
    assert listed.status_code == 200 and "original-" not in listed.text
    [remaining_card] = listed.json()["items"]
    assert remaining_card["id"] == str(second.id)
    retried = await client.post(_url(second), json=pending)
    assert retried.status_code == 200, retried.text
    await db.refresh(second)
    assert second.run_id == child.id and service.aware(second.expires_at) == deadline
    assert starts[-1]["input_payload"] == {second.interrupt_id: pending}
    listed = await client.get("/api/approvals")
    assert listed.status_code == 200 and not listed.json()["items"]
    assert "original-" not in caplog.text and "original-" not in retried.text


async def test_expiry_cursor_keeps_tied_deadlines_and_excludes_later_requests(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rows = await _waiting(db, monkeypatch, "one", "two", "three", "future")
    through = service.now()
    for row in rows[:3]:
        row.expires_at = through
    rows[-1].expires_at = through + timedelta(minutes=5)
    await db.commit()
    expected = sorted(row.id for row in rows[:3])
    first = await service.due_for_expiry(db, limit=2, through=through)
    assert [row.id for row in first] == expected[:2]
    following = await service.due_for_expiry(
        db, limit=2, through=through, after=(first[-1].expires_at, first[-1].id)
    )
    assert [row.id for row in following] == expected[2:]


@pytest.mark.parametrize("ident", [None, "card"])
async def test_a_stored_single_answer_keeps_its_shape_outside_the_graph(
    db: AsyncSession,
    ident: str | None,
) -> None:
    conversation = await seed_conversation(db)
    original = {"decisions": [{"type": "reject"}]}
    resume = build_resume_payload(InputRespondParams(interrupt_id=ident, response=original))
    restored = await restore_redacted_resume_payload(
        db=db,
        conversation=conversation,
        context=unit_context(conversation.user_id),
        resume=resume,
        pending_interrupts=[],
    )
    assert restored == ({ident: original} if ident else original)
    assert resume.input_payload == original


async def test_expiry_leaves_an_active_conversations_request_for_the_next_sweep(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved, (first, second) = await _waiting(db, monkeypatch, "left", "right")
    starts = _started(monkeypatch)
    accepted = await client.post(_url(first), json={"decisions": [{"type": "approve"}]})
    assert accepted.status_code == 200
    second.expires_at = service.now() - timedelta(minutes=1)
    await db.commit()
    assert await inbox.expire_due() == 0
    await db.refresh(second)
    assert second.status == "pending"
    saved.frames[""].pending_writes.append((first.interrupt_id, "__return__", {"done": True}))
    child = await db.get_one(ConversationRun, starts[0]["run_id"], with_for_update=True)
    await transition_run(db, child, "running", worker_instance_id="inbox-test")
    await transition_run(db, child, "interrupted", interrupt_id=second.interrupt_id)
    await db.commit()
    assert await inbox.expire_due() == 1
    await db.refresh(second)
    assert second.status == "expired" and second.run_id == child.id
    assert starts[-1]["input_payload"][second.interrupt_id]["decisions"][0]["type"] == "reject"


@pytest.mark.parametrize("history", ["masked", "missing"])
async def test_a_temporarily_unreadable_masked_card_can_be_answered_after_recovery(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    history: str,
) -> None:
    saved, (card,) = await _waiting(db, monkeypatch, "notes")
    if history == "missing":
        record = (
            await db.scalars(
                select(MessageEvent).where(MessageEvent.assistant_msg_id == str(card.run_id))
            )
        ).one()
        record.events = []
        await db.commit()
    deadline = service.aware(card.expires_at)
    starts = _started(monkeypatch)
    decision = {"decisions": [{"type": "approve"}]}

    async def unavailable(_config: dict[str, Any]) -> None:
        raise OSError("read failed for original-notes")

    with monkeypatch.context() as outage:
        if history == "missing":
            outage.setattr(saved, "aget_tuple", unavailable)
        else:
            outage.setattr(saved, "unavailable", True)
        blocked = await client.post(_url(card), json=decision)
    assert blocked.status_code == 503
    assert blocked.json()["error"]["code"] == "approval_check_unavailable"
    assert not starts and "original-" not in blocked.text
    assert "original-" not in caplog.text
    await db.refresh(card)
    assert card.status == "pending" and card.reason is None and card.decided_at is None
    assert service.aware(card.expires_at) == deadline
    retry = await client.post(_url(card), json=decision)
    assert retry.status_code == 200, retry.text
    [accepted] = starts
    assert accepted["input_payload"] == {card.interrupt_id: decision}
    await db.refresh(card)
    assert card.status == "approved" and card.channel == "inbox"


@pytest.mark.parametrize("reason", ["arguments_changed", "approval_expired", "emergency_stop"])
async def test_recovery_never_overrides_a_changed_expired_or_stopped_request(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    saved, (card,) = await _waiting(db, monkeypatch, "notes")
    assert card.run_id is not None
    starts = _started(monkeypatch)
    decision = {"decisions": [{"type": "approve"}]}
    saved.unavailable = True
    blocked = await client.post(_url(card), json=decision)
    assert blocked.status_code == 503
    if reason == "arguments_changed":
        changed = _payload(card.interrupt_id)
        changed["action_requests"][0]["args"]["token"] = "replacement"
        saved.save(
            "", "new", tasks={card.interrupt_id: Interrupt(id=card.interrupt_id, value=changed)}
        )
    elif reason == "approval_expired":
        card.expires_at = service.now() - timedelta(minutes=1)
        await db.commit()
        expired = await client.post(_url(card), json=decision)
        assert expired.status_code == 409 and expired.json()["error"]["code"] == "approval_expired"
        assert await inbox.expire_due() == 1
    else:
        await service.claim(
            db, service.Claim(card.run_id, {card.interrupt_id: ["reject"]}, "emergency_stop", None)
        )
        await db.commit()
    saved.unavailable = False
    retry = await client.post(_url(card), json=decision)
    assert retry.status_code == 409 and retry.json()["error"]["code"] == "approval_stale"
    assert not starts
    await db.refresh(card)
    assert card.status == ("expired" if reason == "approval_expired" else "canceled")
    assert card.reason == reason


@pytest.mark.parametrize("mismatch", ["duplicate", "unknown", "namespace"])
def test_batch_answers_require_each_selected_pending_id_in_its_own_namespace(
    mismatch: str,
) -> None:
    pending: list[ThreadInterrupt] = [
        {"id": ident, "ns": [f"tools:{ident}"], "value": _payload(ident)}
        for ident in ("left", "right")
    ]
    right, left = [
        InputRespondEntry(
            interrupt_id=item["id"],
            namespace=item["ns"],
            response={"decisions": [{"type": "approve"}]},
        )
        for item in reversed(pending)
    ]
    valid = build_resume_payload(InputRespondParams(responses=[right, left]))
    assert validate_resume_payload(valid, pending) is None
    invalid = {
        "duplicate": right,
        "unknown": left.model_copy(update={"interrupt_id": "old"}),
        "namespace": left.model_copy(update={"namespace": right.namespace}),
    }[mismatch]
    resume = build_resume_payload(InputRespondParams(responses=[right, invalid]))
    refused = validate_resume_payload(resume, pending)
    assert refused is not None and refused.code == "STALE_INTERRUPT"


async def test_an_edit_without_a_matching_original_asks_for_a_replacement_and_keeps_the_request(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved, (card,) = await _waiting(db, monkeypatch, "notes")
    starts = _started(monkeypatch)
    hidden = _payload(card.interrupt_id)
    hidden["action_requests"][0]["args"]["token"] = "<redacted>"
    saved.save(
        "tools:notes",
        "leaf",
        tasks={"ask": Interrupt(id=card.interrupt_id, value=hidden)},
        parents={"": "root"},
    )
    edit = {"type": "edit", "edited_action": {"args": {"token": "<redacted>", "text": "edited"}}}
    refused = await client.post(_url(card), json={"decisions": [edit]})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "REDACTED_EDIT_REQUIRES_REPLACEMENT"
    assert not starts and "original-" not in refused.text
    await db.refresh(card)
    assert card.status == "pending" and card.decided_at is None
