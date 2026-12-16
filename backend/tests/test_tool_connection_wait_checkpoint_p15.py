"""Checkpoint waits and the server resume (3-1, 3-2; 3-A1, 3-A2, 3-A4, 3-A5b, 3-A11, 3-A12,
3-A19).

The run pauses on real graph interrupts in an in-memory checkpointer. The wait recording,
the check job (claim, target check, requirement check, finish), the server's resume command
and its acceptance are real; only the launch of the accepted resume run and the queue
wake-ups are spies.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from ag_ui.core import RunAgentInput
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app import scheduler_tool_connection_waits as job
from app.agent_runtime import checkpointer
from app.approvals import service as approvals
from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.credentials.oauth_refresh import company_keys_after_transaction
from app.exceptions import AppError
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.tool import Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import ag_ui_deferred_delivery as delivery
from app.services import ag_ui_server_submission, conversation_run_service, conversation_run_worker
from app.services import tool_connection_wait_worker as worker
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from app.services.ag_ui_submission import submit_ag_ui_run
from app.services.tool_connection_wait_open import record_checkpoint_wait
from app.services.tool_connection_waits import (
    CanceledWait,
    cancel_wait,
    request_checks,
    snapshot_waits,
)
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.f07_support import (
    Ledger,
    auth_failing_tool,
    calls,
    guard,
    plain_tool,
    run_graph,
    tool_messages,
)
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession, override_get_current_user
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_pending_checkpoint import Answers, PausedChat, ask
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_tool_connection_wait_check_p9 import _bind, _credential, _reload, _tool
from tests.test_tool_connection_wait_submission_p10 import _publish_web_policy, _server_run_id

pytestmark = pytest.mark.asyncio

APPROVAL = {
    "action_requests": [{"name": "review_note", "args": {"body": "Fixture note"}}],
    "review_configs": [{"action_name": "review_note", "allowed_decisions": ["approve"]}],
}
REJECTABLE = {
    "action_requests": [{"name": "review_note", "args": {"body": "Fixture note"}}],
    "review_configs": [{"action_name": "review_note", "allowed_decisions": ["approve", "reject"]}],
}
FLAGS = ("tool_connection_card_enabled", "tool_connection_wait_enabled")


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """The flags of 3-1 are on; the accepted resume runs the server would launch."""
    for name in (*FLAGS, "tool_connection_runtime_enabled"):
        monkeypatch.setattr(settings, name, True)
    runs: list[UUID] = []

    async def healthy() -> bool:
        return True

    async def launch(run_id: UUID) -> None:
        runs.append(run_id)

    async def wake(conversation_id: UUID) -> None:
        return None

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)
    monkeypatch.setattr(delivery, "dispatch_ag_ui_run", launch)
    monkeypatch.setattr(worker, "dispatch_next_for_conversation", wake)
    monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", wake)
    return runs


@pytest.fixture
async def web_chat(
    chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> PausedChat:
    """The paused run is a web chat run of the AG-UI chat router."""
    monkeypatch.setattr(checkpointer, "_checkpointer", chat.saver)
    chat.run.source, chat.run.run_source = "chat", "CHAT"
    await chat.db.commit()
    return chat


def _auth(tool: Tool, *, attempt: int = 1, request: str = "auth-request-a") -> dict[str, Any]:
    """The connection guard's ``auth_required`` interrupt for ``tool``."""
    item = {
        "resource_type": "tool",
        "resource_id": str(tool.id),
        "resource_name": tool.name,
        "tool_names": [tool.name],
        "credential_id": None,
        "definition_key": "http_bearer",
        "fixable_by": "me",
        "connect": {"kind": "binding"},
    }
    return {
        "type": "auth_required",
        "reason": "auth_needed",
        "items": [item],
        "allowed_decisions": ["respond"],
        "auth_request_id": request,
        "attempt": attempt,
    }


async def _pause(chat: PausedChat, **payloads: dict[str, Any]) -> dict[str, str]:
    """Run a graph whose nodes each ask one of ``payloads`` in the same step; the interrupt
    ids by node name. An approval gets its durable approval row."""
    graph = chat.graph(**{name: ask(payload) for name, payload in payloads.items()})
    result = await graph.ainvoke({"answers": []}, chat.config())
    ids = {
        next(name for name, payload in payloads.items() if payload == item.value): item.id
        for item in result["__interrupt__"]
    }
    await chat.set_reported_interrupt(next(iter(ids.values())))
    approvals_asked = [
        approvals.PendingInterrupt(ids[name], payload)
        for name, payload in payloads.items()
        if "action_requests" in payload
    ]
    if approvals_asked:
        await approvals.record_pending(
            chat.db, chat.run, approvals_asked, origin=approvals.RunOrigin()
        )
        await chat.db.commit()
    return ids


async def _connect(db: AsyncSession, wait_id: UUID, *tools: Tool) -> None:
    credential = await _credential(db)
    for tool in tools:
        await _bind(db, tool, credential)
    await request_checks(db, {wait_id})
    await db.commit()


async def _tick() -> None:
    await job.check_due_tool_connection_waits()


async def _resume_runs(db: AsyncSession, parent: UUID) -> list[ConversationRun]:
    return list(
        await db.scalars(
            select(ConversationRun)
            .where(ConversationRun.parent_run_id == parent)
            .execution_options(populate_existing=True)
        )
    )


async def _receipts(db: AsyncSession, conversation_id: UUID) -> list[str]:
    return list(
        await db.scalars(
            select(AgUiCommandReceipt.public_run_id).where(
                AgUiCommandReceipt.conversation_id == conversation_id
            )
        )
    )


async def _waits(db: AsyncSession, run_id: UUID) -> list[ToolConnectionWait]:
    return list(
        await db.scalars(
            select(ToolConnectionWait)
            .where(ToolConnectionWait.source_run_id == run_id)
            .execution_options(populate_existing=True)
        )
    )


async def _answer(chat: PausedChat, *entries: dict[str, Any], run_id: str = "card-answer") -> Any:
    """The browser's resume command from the run's card."""
    command = RunAgentInput.model_validate(
        {
            "threadId": str(chat.conversation.id),
            "runId": run_id,
            "protocolVersion": "1.0",
            "messages": [],
            "resume": list(entries),
        }
    )
    conversation = await chat.db.get_one(Conversation, chat.conversation.id)
    return await submit_ag_ui_run(
        chat.db,
        request=Request({"type": "http", "headers": []}),
        context=chat.context,
        user=await override_get_current_user(),
        conversation=conversation,
        run_input=command,
    )


def _retry(interrupt_id: str, attempt: int = 1) -> dict[str, Any]:
    decision = {"type": "respond", "message": "retry", "attempt": attempt}
    return {"interruptId": interrupt_id, "status": "resolved", "payload": {"decisions": [decision]}}


async def test_the_server_resumes_the_run_once_its_connection_is_confirmed(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A1: the browser is gone; connecting elsewhere resumes the run from its checkpoint.
    The resume run is the original run's child and carries the AG-UI projection version, so
    the chat shows it like any resume."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id

    wait_id = await record_checkpoint_wait(run_id, chat.context)

    assert wait_id is not None
    wait = await _reload(db, await db.get_one(ToolConnectionWait, wait_id))
    assert (wait.target_kind, wait.status, wait.input_id) == ("checkpoint", "verifying", None)
    assert wait.slots == [
        {"interrupt_id": ids["guard"], "auth_request_id": "auth-request-a", "attempt": 1}
    ]
    assert [item["resource"]["id"] for item in wait.requirements] == [str(tool.id)]
    assert abs(wait.available_at - utc_now_naive()) < timedelta(seconds=30)
    await _tick()
    assert (await _reload(db, wait)).status == "waiting"
    assert await _resume_runs(db, run_id) == []

    await _connect(db, wait_id, tool)
    await _tick()

    done = await _reload(db, wait)
    (resumed,) = await _resume_runs(db, run_id)
    assert (done.status, done.continuation) == ("released", "resumed")
    assert done.continuation_run_id == resumed.id
    assert (resumed.source, resumed.parent_run_id) == ("resume", run_id)
    assert (resumed.metadata_json or {})["ag_ui_projection_version"] == "1"
    assert (resumed.metadata_json or {})["resume_decisions"] == [
        {"interrupt_id": ids["guard"], "kind": "auth_required", "decision": "retry", "attempt": 1}
    ]
    assert await _receipts(db, chat.conversation.id) == [_server_run_id(wait_id)]
    assert launched == [resumed.id]
    audit = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "conversation.message_resume",
                AuditEvent.target_id == str(chat.conversation.id),
            )
        )
    ).one()
    assert (audit.event_metadata or {})["tool_connection_wait_id"] == str(wait_id)

    await _tick()
    assert len(await _resume_runs(db, run_id)) == 1


async def test_two_auth_interrupts_of_one_step_wait_once_and_resume_once(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A2: one wait for the run, recorded again without a second; one resume command
    answers both interrupts, each at its own attempt."""
    chat, db = web_chat, web_chat.db
    crm = await _tool(db, chat.conversation.id)
    mail = await _tool(db, chat.conversation.id, "mail_send")
    ids = await _pause(chat, crm=_auth(crm), mail=_auth(mail, attempt=2, request="auth-request-b"))
    run_id = chat.run.id

    first = await record_checkpoint_wait(run_id, chat.context)
    again = await record_checkpoint_wait(run_id, chat.context)

    (wait,) = await _waits(db, run_id)
    assert first == again == wait.id
    assert sorted(wait.slots or [], key=lambda slot: slot["attempt"]) == [
        {"interrupt_id": ids["crm"], "auth_request_id": "auth-request-a", "attempt": 1},
        {"interrupt_id": ids["mail"], "auth_request_id": "auth-request-b", "attempt": 2},
    ]
    assert {item["resource"]["id"] for item in wait.requirements} == {str(crm.id), str(mail.id)}

    await _connect(db, wait.id, crm, mail)
    await _tick()

    done = await _reload(db, wait)
    (resumed,) = await _resume_runs(db, run_id)
    assert (done.status, done.continuation, done.continuation_run_id) == (
        "released",
        "resumed",
        resumed.id,
    )
    assert await _receipts(db, chat.conversation.id) == [_server_run_id(wait.id)]
    assert sorted((resumed.metadata_json or {})["resumed_interrupt_ids"]) == sorted(ids.values())
    assert launched == [resumed.id]


async def test_an_approval_left_with_the_auth_interrupt_holds_the_resume_for_the_user(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A4, 3-A5b: the connection is confirmed while an approval also waits. The wait is
    released for the other answers, not superseded, and nothing resumes; it stays in the
    snapshot past 24 hours while the checkpoint waits. The user's approval then goes with
    the auth retry in one resume."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool), review=APPROVAL)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    wait = await db.get_one(ToolConnectionWait, wait_id)
    assert [slot["interrupt_id"] for slot in wait.slots or []] == [ids["guard"]]

    await _connect(db, wait_id, tool)
    await _tick()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("released", "awaiting_other_slots")
    assert (done.lease_token, done.continuation_run_id) == (None, None)
    assert await _receipts(db, chat.conversation.id) == []
    assert await _resume_runs(db, run_id) == [] and launched == []
    done.updated_at = utc_now_naive() - timedelta(hours=25)
    await db.commit()
    listed = await snapshot_waits(db, chat.context, chat.conversation.id)
    assert [item.id for item in listed] == [wait_id]
    conversation = await db.get_one(Conversation, chat.conversation.id)
    snapshot = await load_ag_ui_snapshot(db, conversation, chat.context)
    (shown,) = snapshot.model_dump(by_alias=True, mode="json")["connectionWaits"]
    assert (shown["status"], shown["continuation"], shown["slots"]) == (
        "released",
        "awaiting_other_slots",
        [{"interruptId": ids["guard"], "authRequestId": "auth-request-a", "attempt": 1}],
    )

    approve = {"decisions": [{"type": "approve"}]}
    await _answer(
        chat,
        _retry(ids["guard"]),
        {"interruptId": ids["review"], "status": "resolved", "payload": approve},
    )
    await db.commit()

    (resumed,) = await _resume_runs(db, run_id)
    assert sorted((resumed.metadata_json or {})["resumed_interrupt_ids"]) == sorted(ids.values())
    assert await snapshot_waits(db, chat.context, chat.conversation.id) == []
    await _tick()
    assert len(await _resume_runs(db, run_id)) == 1


@pytest.mark.parametrize("status", ["waiting", "verifying"])
async def test_a_direct_answer_from_the_card_supersedes_the_wait(
    web_chat: PausedChat, launched: list[UUID], status: str
) -> None:
    """3-A19: the user answers the card while the wait waits; the answer's own transaction
    ends the wait, and the server resumes nothing after it: one resume run."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    wait = await db.get_one(ToolConnectionWait, wait_id)
    wait.status = status
    await db.commit()

    await _answer(chat, _retry(ids["guard"]))
    await db.commit()

    assert (await _reload(db, wait)).status == "superseded"
    await _connect(db, wait_id, tool)
    await _tick()
    assert len(await _resume_runs(db, run_id)) == 1
    assert await _receipts(db, chat.conversation.id) == ["card-answer"]


async def test_a_direct_answer_leaves_a_continuing_wait_to_its_submission(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-1: a ``continuing`` wait is the server's resume in flight; the user's answer leaves
    it, and its submission is then refused (the run was resumed) and ends it superseded."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    await _connect(db, wait_id, tool)
    async with TestSession() as job_db:
        (claimed,) = await worker.claim_due_waits(job_db, chat.context.tenant_id)
        async with company_keys_after_transaction():
            outcome = await worker.current_requirements(job_db, chat.context, claimed)
        await job_db.rollback()
        token = await worker.finish_check(job_db, claimed, outcome)
    assert token is not None
    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == (
        "continuing"
    )

    await _answer(chat, _retry(ids["guard"]))
    await db.commit()
    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == (
        "continuing"
    )
    async with TestSession() as job_db:
        await worker.submit_continuation(job_db, chat.context, claimed, token)

    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == (
        "superseded"
    )
    assert len(await _resume_runs(db, run_id)) == 1
    assert await _receipts(db, chat.conversation.id) == ["card-answer"]


@pytest.mark.parametrize("successor", ["resume", "later"])
async def test_a_run_answered_or_followed_before_its_recording_records_no_wait(
    web_chat: PausedChat, launched: list[UUID], successor: str
) -> None:
    """3-1, 3-A19: the user answered the card while the run still streamed, or a later run
    of the conversation started, before the recording ran. The run is not waiting for the
    server any more, so no wait is recorded for it."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id
    if successor == "resume":
        await _answer(chat, _retry(ids["guard"]))
    else:
        conversation = await db.get_one(Conversation, chat.conversation.id)
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=require_conversation_agent_id(conversation),
            context=chat.context,
            source="chat",
            input_preview="a later question",
        )
    await db.commit()

    assert await record_checkpoint_wait(run_id, chat.context) is None
    assert await _waits(db, run_id) == []


async def test_cancel_answers_the_runs_other_pending_interrupts_too(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A18: the run also waits on an approval. The cancel answers the auth slot with the
    cancel answer and the approval with the cancel status (``reject``) in one resume, so
    the run is canceled, and the wait ends canceled."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool), review=REJECTABLE)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None

    canceled = await cancel_wait(
        db, context=chat.context, conversation_id=chat.conversation.id, wait_id=wait_id
    )
    await db.commit()

    assert canceled == CanceledWait("checkpoint", ended=True, executable=True)
    (resumed,) = await _resume_runs(db, run_id)
    metadata = resumed.metadata_json or {}
    assert sorted(metadata["resumed_interrupt_ids"]) == sorted(ids.values())
    assert metadata["resume_decisions"] == [
        {"interrupt_id": ids["guard"], "kind": "auth_required", "decision": "cancel", "attempt": 1}
    ]
    review = await db.scalar(
        select(ApprovalRequest)
        .where(ApprovalRequest.run_id == run_id, ApprovalRequest.interrupt_id == ids["review"])
        .execution_options(populate_existing=True)
    )
    assert review is not None and (review.status, review.decisions) == ("rejected", ["reject"])
    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == ("canceled")
    assert await _receipts(db, chat.conversation.id) == [_server_run_id(wait_id)]
    assert launched == [resumed.id]


async def test_cancel_of_a_run_whose_approval_cannot_be_rejected_changes_nothing(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A18: an approval that allows only ``approve`` cannot take the cancel answer, so the
    server cannot cancel the run. The cancel is refused with nothing changed (409, the
    code on which the run's card cancels with its own answer) instead of reporting the
    wait canceled while the run still waits."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool), review=APPROVAL)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    conversation_id = chat.conversation.id

    with pytest.raises(AppError) as refused:
        await cancel_wait(
            db, context=chat.context, conversation_id=conversation_id, wait_id=wait_id
        )
    await db.rollback()

    assert (refused.value.status, refused.value.code) == (
        409,
        "TOOL_CONNECTION_WAIT_CHECKPOINT_CANCEL_UNAVAILABLE",
    )
    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == (
        "verifying"
    )
    assert await _resume_runs(db, run_id) == [] and launched == []
    assert (await db.get_one(ConversationRun, run_id, populate_existing=True)).status == (
        "interrupted"
    )
    assert await _receipts(db, conversation_id) == []


@pytest.mark.parametrize("target", ["room", "api", "trigger", "start", "protected"])
async def test_runs_outside_the_web_chat_record_no_wait(
    web_chat: PausedChat, launched: list[UUID], target: str
) -> None:
    """3-A11: a Room run, an external API run, a scheduled run, a run the AG-UI chat router
    did not start and a protected conversation's run keep the card's own answer."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool))
    conversation = await db.get_one(Conversation, chat.conversation.id)
    if target == "room":
        conversation.source = "room"
    elif target == "api":
        chat.run.run_source = "API"
    elif target == "trigger":
        chat.run.run_source = "TRIGGER"
    elif target == "start":
        chat.run.source, chat.run.run_source = "start", None
    else:
        await _publish_web_policy(db)
    await db.commit()

    assert await record_checkpoint_wait(chat.run.id, chat.context) is None
    assert await _waits(db, chat.run.id) == []


async def test_a_resumed_run_that_loses_its_connection_again_waits_again(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-A12: the resume run (source ``resume``) of a web chat run asks again; it gets a wait
    of its own, and the server resumes it once connected."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    graph = chat.graph(guard=ask(_auth(tool), _auth(tool, attempt=2, request="auth-request-b")))
    config = chat.config()
    first = await graph.ainvoke({"answers": []}, config)
    (asked,) = first["__interrupt__"]
    await chat.set_reported_interrupt(asked.id)
    again = await graph.ainvoke(Command(resume={asked.id: {"decisions": []}}), config)
    (second,) = again["__interrupt__"]
    resumed = await chat.continuation(second.id)
    resumed.run_source = "CHAT"
    await db.commit()

    wait_id = await record_checkpoint_wait(resumed.id, chat.context)

    assert wait_id is not None
    wait = await db.get_one(ToolConnectionWait, wait_id)
    assert (wait.source_run_id, wait.slots) == (
        resumed.id,
        [{"interrupt_id": second.id, "auth_request_id": "auth-request-b", "attempt": 2}],
    )
    await _connect(db, wait_id, tool)
    await _tick()
    (next_run,) = await _resume_runs(db, resumed.id)
    done = await _reload(db, wait)
    assert (done.status, done.continuation, done.continuation_run_id) == (
        "released",
        "resumed",
        next_run.id,
    )
    assert launched == [next_run.id]


async def test_a_refusal_with_a_healthy_connection_resumes_only_after_a_check_request(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-5, 3-A12: the run was refused while its credential still looks connected (a plain
    401, or another owner's credential the run does not mark). The check finds nothing to
    fix, so the server does not resume the run into the same refusal on its own; the check
    a connection change or the card asks for resumes it, once."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    credential = await _credential(db)
    await _bind(db, tool, credential)
    chat.run.started_at = utc_now_naive()
    await db.commit()
    refused = _auth(tool)
    refused["items"][0]["credential_id"] = str(credential.id)
    await _pause(chat, guard=refused)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None

    await _tick()
    await _tick()

    wait = await _reload(db, await db.get_one(ToolConnectionWait, wait_id))
    assert (wait.status, wait.lease_token) == ("waiting", None)
    assert await _resume_runs(db, run_id) == [] and launched == []
    assert await _receipts(db, chat.conversation.id) == []

    await request_checks(db, {wait_id})
    await db.commit()
    await _tick()
    await _tick()

    (resumed,) = await _resume_runs(db, run_id)
    done = await _reload(db, wait)
    assert (done.status, done.continuation, done.continuation_run_id) == (
        "released",
        "resumed",
        resumed.id,
    )
    assert launched == [resumed.id]


async def test_a_reconnect_before_the_recording_resumes_the_run_once(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """3-5, 3-A12: the connection is fixed in another tab after the refusal but before its
    wait is recorded, so the change asked for a check of no wait. The recording counts it,
    and the first check resumes the run once."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    credential = await _credential(db)
    await _bind(db, tool, credential)
    chat.run.started_at = utc_now_naive()
    await db.commit()
    refused = _auth(tool)
    refused["items"][0]["credential_id"] = str(credential.id)
    await _pause(chat, guard=refused)
    credential.updated_at = utc_now_naive() + timedelta(seconds=1)
    await db.commit()
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None

    await _tick()
    await _tick()

    (resumed,) = await _resume_runs(db, run_id)
    done = await _reload(db, await db.get_one(ToolConnectionWait, wait_id))
    assert (done.status, done.continuation, done.continuation_run_id) == (
        "released",
        "resumed",
        resumed.id,
    )
    assert launched == [resumed.id]


@pytest.mark.parametrize("flag", [*FLAGS, "tool_connection_runtime_enabled"])
async def test_a_flag_off_records_nothing(
    web_chat: PausedChat, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """Rollout: the wait, runtime and card flags must all be on for a new checkpoint wait."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool))
    monkeypatch.setattr(settings, flag, False)

    assert await record_checkpoint_wait(chat.run.id, chat.context) is None
    assert await _waits(db, chat.run.id) == []


async def test_a_wait_recorded_before_the_flags_went_off_still_resumes(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollout: 3-2's server resume follows no flag, so a recorded wait finishes."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool))
    wait_id = await record_checkpoint_wait(chat.run.id, chat.context)
    assert wait_id is not None
    for flag in (*FLAGS, "tool_connection_runtime_enabled"):
        monkeypatch.setattr(settings, flag, False)

    await _connect(db, wait_id, tool)
    await _tick()

    (resumed,) = await _resume_runs(db, chat.run.id)
    done = await _reload(db, await db.get_one(ToolConnectionWait, wait_id))
    assert (done.status, done.continuation_run_id) == ("released", resumed.id)


async def test_a_run_interrupted_without_a_wait_resumes_with_the_cards_retry(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """Stored work: a run interrupted before the wait (or whose process died before its
    recording) has no wait; the card's ``retry`` answer resumes it as before."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))

    await _answer(chat, _retry(ids["guard"]))
    await db.commit()

    (resumed,) = await _resume_runs(db, chat.run.id)
    assert (resumed.metadata_json or {})["resumed_interrupt_ids"] == [ids["guard"]]
    assert await _waits(db, chat.run.id) == []


@pytest.mark.parametrize("change", ["attempt", "answered"])
async def test_a_changed_attempt_or_a_gone_interrupt_supersedes_the_wait(
    web_chat: PausedChat, launched: list[UUID], change: str
) -> None:
    """3-2: the slot's interrupt was asked again at a new attempt, or is no longer pending:
    the wait ends superseded and the server sends nothing."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    graph = chat.graph(guard=ask(_auth(tool), _auth(tool, attempt=2, request="auth-request-b")))
    config = chat.config()
    first = await graph.ainvoke({"answers": []}, config)
    (asked,) = first["__interrupt__"]
    await chat.set_reported_interrupt(asked.id)
    wait_id = await record_checkpoint_wait(chat.run.id, chat.context)
    assert wait_id is not None
    if change == "attempt":
        again = await graph.ainvoke(Command(resume={asked.id: {"decisions": []}}), config)
        (second,) = again["__interrupt__"]
        await chat.set_reported_interrupt(second.id)
    else:
        await graph.ainvoke(Command(resume={asked.id: {"decisions": []}}), config)
        await graph.ainvoke(Command(resume={"decisions": []}), config)

    await _connect(db, wait_id, tool)
    await _tick()

    assert (await _reload(db, await db.get_one(ToolConnectionWait, wait_id))).status == (
        "superseded"
    )
    assert await _receipts(db, chat.conversation.id) == []
    assert await _resume_runs(db, chat.run.id) == [] and launched == []


async def test_the_run_execution_records_the_wait_once_the_run_is_interrupted(
    launched: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-1, 3-A1: a web chat run that ends on an auth interrupt gets its checkpoint wait
    from the execution itself, after its ``interrupted`` status committed."""
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        tool = await _tool(db, conversation_id)
        conversation = await db.get_one(Conversation, conversation_id)
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="use the CRM",
        )
        await db.commit()
        run_id = run.id
    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "_checkpointer", saver)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    graph = StateGraph(Answers).add_node("guard", ask(_auth(tool)))
    graph = graph.add_edge(START, "guard").add_edge("guard", END).compile(checkpointer=saver)
    paused = await graph.ainvoke(
        {"answers": []},
        {"configurable": run_configurable(str(conversation_id), run_id, TEST_TENANT_ID)},
    )
    (asked,) = paused["__interrupt__"]
    monkeypatch.setattr(conversation_run_worker, "has_interrupt_events", lambda _sink: True)
    monkeypatch.setattr(conversation_run_worker, "interrupt_id_from_events", lambda _s: asked.id)

    async def no_events(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        for chunk in ():
            yield chunk

    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="checkpoint-wait")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=await override_get_current_user(),
        input_payload={"content": "use the CRM"},
        moldy_source="chat",
        executor_fn=no_events,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task

    async with TestSession() as db:
        assert (await db.get_one(ConversationRun, run_id)).status == "interrupted"
        (wait,) = await _waits(db, run_id)
        assert (wait.target_kind, wait.status) == ("checkpoint", "verifying")
        assert wait.slots == [
            {"interrupt_id": asked.id, "auth_request_id": "auth-request-a", "attempt": 1}
        ]


async def test_the_servers_retry_runs_a_succeeded_sibling_call_once() -> None:
    """3-A3: a write that succeeded beside the refused call of the same step is not sent
    again when the server's ``retry`` resumes the run; the refused call's result becomes the
    reconnected notice for the model."""
    ledger = Ledger()
    tools = [auth_failing_tool(ledger, "slack_post", "c1"), plain_tool(ledger, "send_mail")]
    run = run_graph(
        [calls("slack_post", "send_mail"), AIMessage(content="done")], tools, [guard(ledger)]
    )

    first = await run.start()
    (asked,) = first["__interrupt__"]
    assert sorted(ledger.ran) == ["send_mail", "slack_post"]
    decision = {"type": "respond", "message": "retry", "attempt": asked.value["attempt"]}
    done = await run.resume({asked.id: {"decisions": [decision]}})

    assert sorted(ledger.ran) == ["send_mail", "slack_post"]
    reconnected = tool_messages(done)["call-slack_post"]
    assert reconnected.artifact["connection_guard"] == {"code": "reconnected"}
    assert done["messages"][-1].content == "done"


async def test_the_snapshot_card_names_the_resource_and_definition_to_connect(
    web_chat: PausedChat,
) -> None:
    """P4, P5 and the contract (resource.id): the conversation snapshot shows a paused run's
    auth card with the same requirement the live stream carries, so a tab opened later can
    open the connection dialog for that resource and definition."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    conversation = await db.get_one(Conversation, chat.conversation.id)

    snapshot = await load_ag_ui_snapshot(db, conversation, chat.context)

    dumped = snapshot.model_dump(by_alias=True, mode="json")
    (shown,) = [item for item in dumped["interrupts"] if item["id"] == ids["guard"]]
    (item,) = shown["metadata"]["moldy"]["items"]
    connection = item["connection"]
    assert connection["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert (connection["connect"]["kind"], connection["connect"]["definition_key"]) == (
        "binding",
        "http_bearer",
    )
