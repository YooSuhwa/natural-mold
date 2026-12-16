"""Canceling a run that waits for a connection after the connection is gone (3-A18, 1-A10b).

The cancel answers every pending slot without running anything, so the resume that
carries it must not need the run's connections: a deleted binding or an expired key would
otherwise fail the cancel's delivery (``credential_binding_required``) and leave the run
waiting, the card asking for a connection again.

The delivery part starts the accepted resume through the real deferred delivery
(acceptance, sealed payload, tool resolution); only the graph stream is stubbed. The graph
part resumes a real agent graph whose guard and tool list were rebuilt without the
disconnected tool, the way that delivery now resolves it.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import delete, select

from app.agent_runtime.runtime_component_builder import build_agent
from app.models.conversation_run import ConversationRun
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool_connection_wait import ToolConnectionWait
from app.services.tool_connection_wait_open import record_checkpoint_wait
from app.services.tool_connection_waits import cancel_wait
from tests import test_connection_card_deferred_p4 as p4
from tests.authz.f07_support import (
    ME,
    FakeToolModel,
    Ledger,
    auth_failing_tool,
    calls,
    guard,
    guarded,
    plain_tool,
    respond,
    tool_messages,
)
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_connection_card_deferred_p4 import _card_on as _card_on
from tests.test_tool_connection_wait_check_p9 import _bind, _credential, _tool
from tests.test_tool_connection_wait_checkpoint_p15 import (
    REJECTABLE,
    _auth,
    _pause,
    _resume_runs,
    launched,
    web_chat,
)

pytestmark = pytest.mark.asyncio

__all__ = ["_card_on", "chat", "launched", "web_chat"]


async def _wait_status(db: Any, wait_id: UUID) -> str:
    return str(
        await db.scalar(
            select(ToolConnectionWait.status)
            .where(ToolConnectionWait.id == wait_id)
            .execution_options(populate_existing=True)
        )
    )


@pytest.mark.parametrize("approval", [False, True])
async def test_cancel_after_the_connection_was_removed_still_ends_the_run(
    web_chat: PausedChat,
    launched: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    approval: bool,
) -> None:
    """S03, 3-A18: the binding the run had is deleted while the run waits; the card's
    "작업 취소" still ends the run (its cancel resume starts and is not failed for the
    missing connection) and the wait ends canceled. With a rejectable approval in the same
    step the cancel answers it too, in the same single resume."""
    chat, db = web_chat, web_chat.db
    streams = p4._streams(monkeypatch)
    tool = await _tool(db, chat.conversation.id, "calendar")
    await _bind(db, tool, await _credential(db))
    answers: dict[str, dict[str, Any]] = {"guard": _auth(tool)}
    if approval:
        answers["review"] = REJECTABLE
    await _pause(chat, **answers)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    await db.execute(
        delete(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    await db.commit()

    await cancel_wait(
        db, context=chat.context, conversation_id=chat.conversation.id, wait_id=wait_id
    )
    await db.commit()

    assert await _wait_status(db, wait_id) == "canceled"
    (resumed,) = await _resume_runs(db, run_id)
    assert launched == [resumed.id]
    _returned, started = await p4._deliver(resumed.id)
    stored = await p4._stored(resumed.id)
    assert (stored.status, stored.error_code) != ("failed", "credential_binding_required")
    assert stored.status != "failed" and started
    assert len(streams) == 1
    names = {str(config.get("name")) for config in getattr(streams[0], "tools_config", None) or ()}
    assert "calendar" not in names
    assert len(await _resume_runs(db, run_id)) == 1
    original = await db.get_one(ConversationRun, run_id, populate_existing=True)
    assert original.status == "interrupted"


@pytest.mark.parametrize("decision", ["retry", "cancel"])
async def test_the_cards_own_answer_after_the_connection_was_removed(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """The run's card answers itself (no wait). Its "작업 취소" also ends the run without the
    connection; a resume that may run the tool (a retry) still fails its delivery for the
    missing connection, as before."""
    from tests.test_connection_card_deferred_p4 import _deliver, _stored
    from tests.test_tool_connection_wait_checkpoint_p15 import _answer, _retry

    chat, db = web_chat, web_chat.db
    streams = p4._streams(monkeypatch)
    tool = await _tool(db, chat.conversation.id, "calendar")
    await _bind(db, tool, await _credential(db))
    ids = await _pause(chat, guard=_auth(tool))
    await db.execute(
        delete(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    await db.commit()

    answer = _retry(ids["guard"])
    answer["payload"]["decisions"][0]["message"] = decision
    await _answer(chat, answer)
    (resumed,) = await _resume_runs(db, chat.run.id)
    await _deliver(resumed.id)

    stored = await _stored(resumed.id)
    if decision == "retry":
        assert (stored.status, stored.error_code) == ("failed", "credential_binding_required")
        assert streams == []
    else:
        assert stored.status != "failed" and stored.error_code is None
        assert len(streams) == 1


@pytest.mark.parametrize("asked", ["before_call", "after_401"])
async def test_a_cancel_resume_without_the_tool_ends_without_running_anything(
    asked: str,
) -> None:
    """The graph the cancel resumes is built without the disconnected tool (its guard no
    longer knows it). The recorded cancel still answers the pending auth interrupt: no tool
    runs, the model is not asked again, and the calls are answered as cancelled."""
    ledger = Ledger()
    credential = "cred-calendar"
    saver = MemorySaver()
    config = {"configurable": {"thread_id": "cancel-without-tool"}}
    if asked == "before_call":
        from app.agent_runtime.runtime.connection_guard_policy import CredentialState

        ledger.states[credential] = CredentialState("expired", ME, "mcp_oauth2")
        calendar = plain_tool(ledger, "calendar")
    else:
        calendar = auth_failing_tool(ledger, "calendar", credential)
    docs = plain_tool(ledger, "docs")
    first: list[BaseMessage] = [calls("calendar", "docs"), AIMessage("should not be asked")]
    agent = build_agent(
        FakeToolModel(responses=first),
        [calendar, docs],
        "test",
        middleware=[guard(ledger, guarded={"calendar": guarded("calendar", credential)})],
        checkpointer=saver,
    )
    paused = await agent.ainvoke({"messages": [("user", "go")]}, config)
    assert paused.get("__interrupt__")
    ran_before = list(ledger.ran)

    rebuilt = build_agent(
        FakeToolModel(responses=list[BaseMessage]([AIMessage("should not be asked")])),
        [docs],
        "test",
        middleware=[guard(ledger)],
        checkpointer=saver,
    )
    done = await rebuilt.ainvoke(Command(resume=respond("cancel")), config)

    assert not done.get("__interrupt__")
    assert ledger.ran == ran_before
    assert all(message.content != "should not be asked" for message in done["messages"])
    answered = tool_messages(done)
    assert "cancelled" in str(answered["call-calendar"].content)
    if asked == "before_call":
        assert ledger.ran == [] and answered["call-docs"].status == "error"


async def test_after_the_rollback_a_connected_slot_still_resumes_with_the_approval(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """S07, 3-A4, 3-A5b, rollback (wait flag off, release script, card flag off): a run
    whose connection was confirmed while an approval waits keeps its released wait in the
    snapshot, also 25 hours later, so the previous card (no requirement) registers the auth
    retry of the same attempt; the approval then resumes the run once with both answers."""
    from datetime import timedelta

    from app.config import settings
    from app.models.conversation import Conversation
    from app.models.conversation_run import utc_now_naive
    from app.services.ag_ui_snapshot import load_ag_ui_snapshot
    from tests.test_tool_connection_wait_checkpoint_p15 import (
        APPROVAL,
        _answer,
        _connect,
        _reload,
        _retry,
        _tick,
    )
    from tests.test_tool_connection_wait_cleanup_p10 import release_script

    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool), review=APPROVAL)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    await _connect(db, wait_id, tool)
    await _tick()
    wait = await _reload(db, await db.get_one(ToolConnectionWait, wait_id))
    assert (wait.status, wait.continuation) == ("released", "awaiting_other_slots")
    wait.updated_at = utc_now_naive() - timedelta(hours=25)
    await db.commit()

    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    await release_script._run(release_script._build_parser().parse_args([]))
    for flag in ("tool_connection_card_enabled", "tool_connection_runtime_enabled"):
        monkeypatch.setattr(settings, flag, False)

    conversation = await db.get_one(Conversation, chat.conversation.id)
    dumped = (await load_ag_ui_snapshot(db, conversation, chat.context)).model_dump(
        by_alias=True, mode="json"
    )
    (shown,) = dumped["connectionWaits"]
    assert (shown["status"], shown["continuation"], shown["slots"]) == (
        "released",
        "awaiting_other_slots",
        [{"interruptId": ids["guard"], "authRequestId": "auth-request-a", "attempt": 1}],
    )
    (card,) = [item for item in dumped["interrupts"] if item["id"] == ids["guard"]]
    assert "connection" not in card["metadata"]["moldy"]["items"][0]
    assert card["metadata"]["moldy"]["attempt"] == 1

    approve = {"decisions": [{"type": "approve"}]}
    await _answer(
        chat,
        _retry(ids["guard"]),
        {"interruptId": ids["review"], "status": "resolved", "payload": approve},
    )
    await db.commit()
    (resumed,) = await _resume_runs(db, run_id)
    assert sorted((resumed.metadata_json or {})["resumed_interrupt_ids"]) == sorted(ids.values())
    await _tick()
    assert len(await _resume_runs(db, run_id)) == 1


@pytest.mark.parametrize("approve", [False, True])
async def test_a_question_answered_cancel_still_needs_the_connections(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch, approve: bool
) -> None:
    """S03: only the connection card's cancel ends the run without its connections. A
    question answered with the text "cancel", alone or beside an approved call, continues
    the run, so the deleted binding fails its delivery as any other answer does and the
    approved call never runs without its tool."""
    from tests.test_ag_ui_pending_checkpoint import question
    from tests.test_tool_connection_wait_checkpoint_p15 import _answer

    chat, db = web_chat, web_chat.db
    streams = p4._streams(monkeypatch)
    tool = await _tool(db, chat.conversation.id, "calendar")
    await _bind(db, tool, await _credential(db))
    decisions: list[dict[str, Any]] = [{"type": "respond", "message": "cancel"}]
    if approve:
        review = {
            "action_requests": [
                {"name": "ask_user", "args": {"question": "Which day?"}},
                {"name": "calendar", "args": {"day": "tomorrow"}},
            ],
            "review_configs": [
                {"action_name": "ask_user", "allowed_decisions": ["respond"]},
                {"action_name": "calendar", "allowed_decisions": ["approve", "reject"]},
            ],
        }
        interrupt_id = (await _pause(chat, review=review))["review"]
        decisions.append({"type": "approve"})
    else:
        interrupt_id = (await _pause(chat, q=question("Which day?")))["q"]
    await db.execute(
        delete(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == tool.id)
    )
    await db.commit()

    await _answer(
        chat,
        {"interruptId": interrupt_id, "status": "resolved", "payload": {"decisions": decisions}},
    )
    (resumed,) = await _resume_runs(db, chat.run.id)
    await p4._deliver(resumed.id)

    stored = await p4._stored(resumed.id)
    assert (stored.status, stored.error_code) == ("failed", "credential_binding_required")
    assert streams == []


async def test_a_cancel_ends_the_run_without_refreshing_an_expired_token(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """S03: a cancel runs no tool, so its resume takes the run's connections as stored. With
    an expired OAuth token and the provider down the card's "작업 취소" still ends the run,
    and the provider is never asked for a new token (a refresh rotates it)."""
    from tests.test_tool_connection_wait_checkpoint_p15 import _answer, _retry

    chat, db = web_chat, web_chat.db
    streams = p4._streams(monkeypatch)
    server = await p4._required_oauth_mcp(chat)
    asked = _auth(cast(Any, server))
    asked["items"][0].update(
        resource_type="mcp_server",
        tool_names=["calendar-tool"],
        definition_key="mcp_oauth2",
        connect={"kind": "oauth"},
    )
    ids = await _pause(chat, guard=asked)
    refreshed = p4._provider_down(monkeypatch)

    answer = _retry(ids["guard"])
    answer["payload"]["decisions"][0]["message"] = "cancel"
    await _answer(chat, answer)
    (resumed,) = await _resume_runs(db, chat.run.id)
    await p4._deliver(resumed.id)

    stored = await p4._stored(resumed.id)
    assert stored.status != "failed" and stored.error_code is None
    assert refreshed == []
    assert len(streams) == 1
