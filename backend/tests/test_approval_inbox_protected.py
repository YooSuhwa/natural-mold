"""A protected chat's approval is decided from the inbox under the chat's own checks."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Response
from httpx import AsyncClient
from sqlalchemy import select
from starlette.requests import Request

from app.agent_runtime import checkpointer
from app.agent_runtime.langgraph_pending_inputs import pending_input_requested_events
from app.agent_runtime.protocol_persistence import persistable_protocol_event
from app.approvals import inbox, service
from app.conversation_gate.policy import current_web_ingress_policy
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.user import User
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import conversation_run_queue_worker, conversation_run_worker, trace_storage
from app.services.ag_ui_server_submission import resume_command
from tests.conftest import TestSession, override_get_current_user
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask, question
from tests.test_ag_ui_pending_checkpoint import chat as chat

APPROVE = {"decisions": [{"type": "approve"}]}
MEMO = "alice@example.test로 다시 요청해 주세요"
EMAIL = "bora@example.org"
CARD = 4111111111111111
SHOWN = {"amount": 1, "to": "[이메일]", "body": "note"}
PRIVATE = {
    "text": {"body": f"담당자 {EMAIL}에게 전달"},
    "masked": {"to": EMAIL},
    "integer": {"amount": CARD},
    "decimal": {"amount": float(CARD)},
}


def _payload(**args: Any) -> dict[str, Any]:
    return {
        "action_requests": [{"name": "review_note", "args": args or {"body": "note"}}],
        "review_configs": [
            {"action_name": "review_note", "allowed_decisions": ["approve", "edit", "reject"]}
        ],
    }


@pytest.fixture
def started(chat: PausedChat, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The accepted answer goes through its real delivery up to the start of the run."""
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", TestSession)
    monkeypatch.setattr(checkpointer, "_checkpointer", chat.saver)
    start = AsyncMock()
    for worker in (conversation_run_queue_worker, conversation_run_worker):
        monkeypatch.setattr(worker, "start_conversation_run", start)
    return start


def _delivered(started: AsyncMock, child: ConversationRun) -> dict[str, Any]:
    """The one decision the resumed run was started with."""
    assert child.error_code is None
    started.assert_awaited_once()
    assert started.await_args is not None
    assert started.await_args.kwargs["run_id"] == child.id
    [answer] = started.await_args.kwargs["input_payload"].values()
    [decision] = answer["decisions"]
    return decision


async def _protect(chat: PausedChat, mode: Any = "enforce", **config: Any) -> None:
    tenant = await chat.db.get_one(Tenant, chat.context.tenant_id)
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(web_mode=mode, **config).model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    await chat.db.commit()


async def _ask(
    chat: PausedChat, *, persist: bool = False, **nodes: dict[str, Any]
) -> ApprovalRequest:
    """Stop the protected turn on ``nodes``; the approval among them is recorded."""
    policy = await current_web_ingress_policy(chat.db, chat.context.tenant_id)
    if policy.mode != "off":
        assert policy.surface == "web_chat"
        chat.run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    graph = chat.graph(**{name: ask(payload) for name, payload in nodes.items()})
    paused = await graph.ainvoke({"answers": []}, chat.config(), durability="sync")
    if persist:
        events = await pending_input_requested_events(
            graph,
            dict(chat.config()),
            run_id=str(chat.run.id),
            thread_id=str(chat.conversation.id),
            emitted=[],
        )
        persisted = [persistable_protocol_event(event) for event in events]
        assert "<redacted>" in str(persisted)
        await trace_storage.append_events(
            chat.db,
            conversation_id=chat.conversation.id,
            assistant_msg_id=str(chat.run.id),
            events_chunk=persisted,
        )
    slots = [slot for slot in paused["__interrupt__"] if "action_requests" in slot.value]
    await chat.set_reported_interrupt(slots[0].id)
    [row] = await service.record_pending(
        chat.db,
        chat.run,
        [service.PendingInterrupt(slot.id, slot.value) for slot in slots],
        origin=service.RunOrigin("Mail agent"),
    )
    await chat.db.commit()
    return row


async def _decide(client: AsyncClient, row: ApprovalRequest, body: dict[str, Any]) -> Any:
    return await client.post(f"/api/approvals/{row.id}/decision", json=body)


@pytest.fixture
def answer_from(
    chat: PausedChat, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, where: str
) -> Any:
    monkeypatch.setattr(
        "app.routers.conversation_ag_ui_commands.ag_ui_run_response",
        AsyncMock(side_effect=lambda *_: Response()),
    )

    async def send(row: ApprovalRequest, decision: dict[str, Any]) -> Any:
        decisions = {"decisions": [decision]}
        if where == "inbox":
            return await _decide(client, row, decisions)
        answer = {"interruptId": row.interrupt_id, "status": "resolved", "payload": decisions}
        return await client.post(
            f"/api/conversations/{chat.conversation.id}/ag-ui/runs",
            json=resume_command(chat.conversation.id, uuid4(), [answer]),
        )

    return send


def _edit(**args: Any) -> dict[str, Any]:
    return {"type": "edit", "edited_action": {"args": args}}


async def _children(chat: PausedChat) -> list[ConversationRun]:
    return list(
        await chat.db.scalars(
            select(ConversationRun).where(ConversationRun.parent_run_id == chat.run.id)
        )
    )


async def _still_pending(chat: PausedChat, row: ApprovalRequest) -> None:
    await chat.db.refresh(row)
    assert (row.status, row.resumed_run_id, row.decision_no) == ("pending", None, 0)
    assert await _children(chat) == []


@pytest.mark.parametrize(
    ("decision", "status"),
    [
        ({"type": "approve"}, "approved"),
        ({"type": "reject"}, "rejected"),
        ({"type": "edit", "edited_action": {"args": {"body": "short note"}}}, "edited"),
    ],
)
async def test_a_decision_continues_the_protected_run_once(
    chat: PausedChat,
    client: AsyncClient,
    started: AsyncMock,
    decision: dict[str, Any],
    status: str,
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload())

    result = await _decide(client, row, {"decisions": [decision]})

    assert result.status_code == 200, result.text
    assert result.json()["status"] == status
    await chat.db.refresh(row)
    [child] = await _children(chat)
    assert (row.status, row.channel, row.resumed_run_id) == (status, "inbox", child.id)
    assert row.decided_by == chat.context.user_id
    await chat.db.refresh(chat.run)
    pinned = (chat.run.metadata_json or {})[ADMISSION_METADATA_KEY]
    assert (child.metadata_json or {})[ADMISSION_METADATA_KEY] == pinned
    assert _delivered(started, child)["type"] == decision["type"]

    again = await _decide(client, row, APPROVE)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "approval_stale")
    assert [run.id for run in await _children(chat)] == [child.id]
    started.assert_awaited_once()


async def test_the_memo_is_masked_like_an_answer_in_the_chat(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload())

    result = await _decide(client, row, {"decisions": [{"type": "reject", "message": MEMO}]})

    assert result.status_code == 200, result.text
    [child] = await _children(chat)
    memo = _delivered(started, child)["message"]
    assert "alice@example.test" not in memo and "다시 요청해 주세요" in memo


async def test_the_memo_is_refused_when_the_company_blocks_private_data(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat, on_detection="block")
    row = await _ask(chat, review=_payload())

    result = await _decide(client, row, {"decisions": [{"type": "reject", "message": MEMO}]})

    assert result.status_code == 422
    assert result.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
    await _still_pending(chat, row)
    started.assert_not_awaited()


@pytest.mark.parametrize("where", ["inbox", "chat"])
@pytest.mark.parametrize("private", PRIVATE.values(), ids=PRIVATE)
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_an_edit_that_adds_private_data_is_refused_before_it_is_kept(
    chat: PausedChat,
    started: AsyncMock,
    answer_from: Any,
    private: dict[str, Any],
    on_detection: str,
) -> None:
    await _protect(chat, on_detection=on_detection)
    row = await _ask(chat, review=_payload(**SHOWN))

    refused = await answer_from(row, _edit(**SHOWN | private))

    assert refused.status_code == 422, refused.text
    error = refused.json()["error"]
    assert error["code"] == "CONVERSATION_GATE_PRIVATE_EDIT"
    assert "개인정보를 빼고 다시 고쳐 주세요" in error["message"]
    await _still_pending(chat, row)
    started.assert_not_awaited()

    corrected = SHOWN | {"amount": 2, "body": "short note"}
    result = await answer_from(row, _edit(**corrected))

    assert result.status_code == 200, result.text
    [child] = await _children(chat)
    assert _delivered(started, child)["edited_action"]["args"] == corrected


@pytest.mark.parametrize("where", ["inbox", "chat"])
@pytest.mark.parametrize("private", PRIVATE.values(), ids=PRIVATE)
@pytest.mark.parametrize("mode", ["observe", "off"])
async def test_a_company_that_does_not_enforce_takes_any_edit(
    chat: PausedChat, started: AsyncMock, answer_from: Any, private: dict[str, Any], mode: str
) -> None:
    if mode != "off":
        await _protect(chat, mode)
    row = await _ask(chat, review=_payload(**SHOWN))
    typed = SHOWN | private

    result = await answer_from(row, _edit(**typed))

    assert result.status_code == 200, result.text
    await chat.db.refresh(row)
    [child] = await _children(chat)
    assert (row.status, _delivered(started, child)["edited_action"]["args"]) == ("edited", typed)


@pytest.mark.parametrize("where", ["inbox", "chat"])
@pytest.mark.parametrize("on_detection", ["redact", "block"])
async def test_an_edit_keeps_what_the_card_already_showed(
    chat: PausedChat, started: AsyncMock, answer_from: Any, on_detection: str
) -> None:
    await _protect(chat, on_detection=on_detection)
    shown = {"to": EMAIL, "amount": CARD, "body": "note"}
    row = await _ask(chat, review=_payload(**shown))
    typed = shown | {"body": "short note"}

    result = await answer_from(row, _edit(**typed))

    assert result.status_code == 200, result.text
    await chat.db.refresh(row)
    [child] = await _children(chat)
    assert (row.status, _delivered(started, child)["edited_action"]["args"]) == ("edited", typed)


@pytest.mark.parametrize("where", ["inbox", "chat"])
async def test_a_card_that_asks_for_the_recipient_takes_the_address(
    chat: PausedChat, started: AsyncMock, answer_from: Any
) -> None:
    await _protect(chat)
    name = "confirm_gmail_recipient"
    config = {"action_name": name, "allowed_decisions": ["edit", "reject"]}
    args = {"to": "[이메일]", "subject": "note", "body": "reviewed"}
    row = await _ask(
        chat,
        review={
            "action_requests": [{"name": name, "args": args}],
            "review_configs": [config | {"private_binding": "g" * 64}],
        },
    )

    result = await answer_from(row, _edit(**args | {"to": EMAIL}))

    assert result.status_code == 200, result.text
    await chat.db.refresh(row)
    [child] = await _children(chat)
    sent = _delivered(started, child)["edited_action"]["args"]
    assert (row.status, sent) == ("edited", args | {"to": sent["to"]})
    assert re.fullmatch("[g-v]{32}", sent["to"])


async def test_a_changed_policy_refuses_the_decision(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload())
    await _protect(chat, prohibit_original=True)

    result = await _decide(client, row, APPROVE)

    assert result.json()["error"]["code"] == "CONVERSATION_GATE_STALE_POLICY"
    await _still_pending(chat, row)
    started.assert_not_awaited()


async def test_someone_else_cannot_decide(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload())
    other = User(email="other@example.test", name="Other")
    chat.db.add(other)
    await chat.db.flush()
    row.decider_user_id = other.id
    await chat.db.commit()

    result = await _decide(client, row, APPROVE)

    assert (result.status_code, result.json()["error"]["code"]) == (404, "approval_not_found")
    await _still_pending(chat, row)
    started.assert_not_awaited()


async def test_a_question_waiting_with_the_approval_is_answered_in_the_chat(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload(), extra=question("언제 보낼까요?"))

    result = await _decide(client, row, APPROVE)

    assert (result.status_code, result.json()["error"]["code"]) == (409, "approval_in_chat")
    await _still_pending(chat, row)
    started.assert_not_awaited()


@pytest.mark.parametrize("with_question", [True, False])
async def test_masked_event_keeps_all_protected_prompts_together(
    chat: PausedChat, client: AsyncClient, started: AsyncMock, with_question: bool
) -> None:
    await _protect(chat)
    extra = {"extra": question("언제 보낼까요?")} if with_question else {}
    row = await _ask(chat, persist=True, review=_payload(token="private-value"), **extra)

    result = await _decide(client, row, APPROVE)

    assert "private-value" not in result.text
    if with_question:
        assert (result.status_code, result.json()["error"]["code"]) == (409, "approval_in_chat")
        await _still_pending(chat, row)
        started.assert_not_awaited()
    else:
        assert result.status_code == 200, result.text
        [child] = await _children(chat)
        assert _delivered(started, child)["type"] == "approve"


async def test_a_newer_run_does_not_receive_the_reviewed_decision(
    chat: PausedChat, started: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat's check reads the latest run; the inbox decision belongs to its own run."""
    await _protect(chat)
    row = await _ask(chat, review=_payload())
    reviewed = row.id
    newer = ConversationRun(
        conversation_id=chat.conversation.id,
        agent_id=chat.run.agent_id,
        tenant_id=chat.context.tenant_id,
        org_id=chat.context.org_id,
        user_id=chat.context.user_id,
        source="chat",
        status="completed",
        interrupt_id=row.interrupt_id,
        metadata_json=chat.run.metadata_json,
    )
    chat.db.add(newer)
    await chat.db.flush()
    await service.record_pending(
        chat.db,
        newer,
        [service.PendingInterrupt(row.interrupt_id, _payload())],
        origin=service.RunOrigin("Mail agent"),
    )
    await chat.db.commit()
    from app.services import ag_ui_resume, ag_ui_submission

    same_interrupt = await chat.read()
    monkeypatch.setattr(
        ag_ui_resume, "read_pending_checkpoint", AsyncMock(return_value=same_interrupt)
    )
    original = ag_ui_submission.accept_ag_ui_command

    async def switch_parent(db: Any, **kwargs: Any) -> Any:
        chat.run.status, newer.status = "completed", "interrupted"
        await db.merge(chat.run)
        await db.merge(newer)
        await db.commit()
        return await original(db, **kwargs)

    monkeypatch.setattr(ag_ui_submission, "accept_ag_ui_command", switch_parent)
    with pytest.raises(inbox.InboxError) as refused:
        await inbox.decide(
            chat.db,
            approval_id=reviewed,
            decisions=APPROVE["decisions"],
            user=await override_get_current_user(),
            context=chat.context,
            request=Request({"type": "http", "headers": []}),
        )

    assert refused.value.code == "approval_stale"
    rows = await chat.db.scalars(select(ApprovalRequest))
    assert [(item.status, item.resumed_run_id) for item in rows] == [("pending", None)] * 2
    assert not await chat.db.scalar(
        select(ConversationRun.id).where(ConversationRun.parent_run_id.is_not(None))
    )
    started.assert_not_awaited()


async def test_an_expired_request_is_not_approved(
    chat: PausedChat, client: AsyncClient, started: AsyncMock
) -> None:
    await _protect(chat)
    row = await _ask(chat, review=_payload())
    row.expires_at = service.now() - timedelta(seconds=1)
    await chat.db.commit()

    result = await _decide(client, row, APPROVE)

    assert (result.status_code, result.json()["error"]["code"]) == (409, "approval_expired")
    await _still_pending(chat, row)
    started.assert_not_awaited()
