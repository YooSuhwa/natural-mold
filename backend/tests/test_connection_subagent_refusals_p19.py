"""Tool connection card, stage 5, subagents (5-A2): a subagent refused for a connection
problem still gets a string tool result, and its connection requirement reaches the parent
run, which keeps it with the tools it left out at start; the snapshot shows it under the
parent's last answer as a skipped tool."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.agent_runtime.runtime.connection_guard import GUARD_PIN_KEY
from app.agent_runtime.runtime.connection_guard_items import watch_refused_connections
from app.agent_runtime.runtime.connection_guard_policy import CredentialState
from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import AgUiSnapshotMessageLink
from app.services import conversation_run_service, conversation_run_worker
from app.services.ag_ui_snapshot import _attach_connection_skipped, _skipped_by_run
from tests.authz.f07_support import (
    ME,
    OTHER,
    Ledger,
    auth_failing_tool,
    calls,
    guard,
    guarded,
    plain_tool,
    run_graph,
    tool_messages,
)
from tests.authz.run_fixture_config import run_fixture_config
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

DONE = AIMessage(content="done")
DRIVE = str(uuid.uuid4())
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
STARTED = {
    "version": 1,
    "reason": "missing",
    "required": False,
    "resource": {"type": "tool", "id": str(uuid.uuid4()), "name": "Search"},
    "tool_names": ["Search"],
    "subject_user_id": str(TEST_USER_ID),
    requirements.LEFT_OUT_BY_KEY: str(TEST_USER_ID),
}


async def _refused_subagent_step(seen: list[dict[str, Any]] | None) -> dict[str, Any]:
    """One subagent graph (``refuse`` mode): ``a`` meets an expired connection before the
    call, ``slack_post`` a 401 after it."""
    ledger = Ledger()
    ledger.states["c1"] = CredentialState("expired", ME, "mcp_oauth2")
    tools = [plain_tool(ledger, "a"), auth_failing_tool(ledger, "slack_post", "c2")]
    middleware = [
        guard(
            ledger,
            mode="refuse",
            guarded={"a": replace(guarded("a", "c1"), resource_id=DRIVE)},
        )
    ]
    graph = run_graph([calls("a", "slack_post"), DONE], tools, middleware)
    if seen is None:
        return await graph.start()
    with watch_refused_connections(seen):
        return await graph.start()


def _results(result: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {key: (m.content, m.artifact) for key, m in tool_messages(result).items()}


async def test_a_refused_subagent_call_hands_its_requirement_to_the_watching_run() -> None:
    seen: list[dict[str, Any]] = []
    watched = await _refused_subagent_step(seen)
    unwatched = await _refused_subagent_step(None)

    assert _results(watched) == _results(unwatched)
    assert isinstance(tool_messages(watched)["call-a"].content, str)
    assert watched["messages"][-1].content == "done"
    by_tool = {tuple(req["tool_names"]): req for req in seen}
    assert set(by_tool) == {("a",), ("slack_post",)}
    for req in seen:
        assert (req["phase"], req["required"], req["fixable_by"]) == ("in_run", False, "me")
        assert requirements.LEFT_OUT_BY_KEY not in req
    assert by_tool[("a",)]["reason"] == "expired"
    assert by_tool[("a",)]["resource"]["id"] == DRIVE
    assert by_tool[("slack_post",)]["resource"]["name"] == "Slack"


async def test_one_resource_refused_twice_is_one_requirement_with_both_tools() -> None:
    ledger = Ledger()
    ledger.states["c1"] = CredentialState("expired", ME, "mcp_oauth2")
    first = replace(guarded("a", "c1"), resource_id=DRIVE)
    second = replace(first, name="b")
    middleware = [guard(ledger, mode="refuse", guarded={"a": first, "b": second})]
    tools = [plain_tool(ledger, "a"), plain_tool(ledger, "b")]
    seen: list[dict[str, Any]] = []
    with watch_refused_connections(seen):
        await run_graph([calls("a", "b"), DONE], tools, middleware).start()

    assert [req["tool_names"] for req in seen] == [["a", "b"]]


async def _seed_run(
    conversation_id: uuid.UUID | None = None, *, resumes: uuid.UUID | None = None
) -> tuple[uuid.UUID, uuid.UUID]:
    conversation_id = conversation_id or await seed_conversation_with_agent()
    async with TestSession() as db:
        conv = await db.get(Conversation, conversation_id)
        assert conv is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conv),
            context=unit_context(TEST_USER_ID),
            source="chat" if resumes is None else "resume",
            input_preview="delegate",
            parent_run_id=resumes,
            interrupt_id=None if resumes is None else "hitl-1",
            allow_legacy_resume=resumes is not None,
        )
        run.metadata_json = {**(run.metadata_json or {}), requirements.SKIPPED_KEY: [STARTED]}
        await db.commit()
        return conversation_id, run.id


async def _execute(
    conversation_id: uuid.UUID, run_id: uuid.UUID, *, refuses: bool = True
) -> ConversationRun:
    async def parent(*_args: Any, **_kwargs: Any) -> AsyncGenerator[str, None]:
        if refuses:
            await _refused_subagent_step(None)
        if False:
            yield ""

    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test User")
    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="subagent-refusal")
    await conversation_run_worker.start_conversation_run(
        run_id=run_id,
        conversation_id=conversation_id,
        cfg=await run_fixture_config(run_id, TestSession),
        user=user,
        input_payload={"content": "delegate"},
        moldy_source="chat",
        executor_fn=parent,
        registry=registry,
    )
    task = registry.get(run_id)
    assert task is not None
    await task
    async with TestSession() as db:
        finished = await db.get(ConversationRun, run_id)
        assert finished is not None
        return finished


async def _parent_run_with_refusing_subagent(monkeypatch: pytest.MonkeyPatch) -> ConversationRun:
    return await _execute(*await _seed_run())


def _interrupting(monkeypatch: pytest.MonkeyPatch, interrupts: bool) -> None:
    monkeypatch.setattr(conversation_run_worker, "has_interrupt_events", lambda _sink: interrupts)
    monkeypatch.setattr(conversation_run_worker, "interrupt_id_from_events", lambda _sink: "hitl-1")


async def test_the_parent_run_adds_its_subagents_refusals_to_what_it_left_out_at_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    finished = await _parent_run_with_refusing_subagent(monkeypatch)

    assert finished.status == "completed"
    stored = (finished.metadata_json or {})[requirements.SKIPPED_KEY]
    assert stored[0] == STARTED
    assert sorted(tuple(item["tool_names"]) for item in stored[1:]) == [("a",), ("slack_post",)]
    assert all(item["required"] is False for item in stored[1:])


async def test_with_the_card_flag_off_the_parent_keeps_only_what_it_left_out_at_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    finished = await _parent_run_with_refusing_subagent(monkeypatch)

    assert (finished.metadata_json or {})[requirements.SKIPPED_KEY] == [STARTED]


async def test_a_resumed_parent_shows_the_refusals_from_before_its_interrupt_under_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    _interrupting(monkeypatch, True)
    conversation_id, first_id = await _seed_run()
    interrupted = await _execute(conversation_id, first_id)
    _interrupting(monkeypatch, False)
    _, resume_id = await _seed_run(conversation_id, resumes=first_id)
    resumed = await _execute(conversation_id, resume_id, refuses=False)

    assert (interrupted.status, resumed.status) == ("interrupted", "completed")
    assert (interrupted.metadata_json or {})[requirements.SKIPPED_KEY] == [STARTED]
    messages = [
        {"id": "m-1", "role": "assistant", "content": ""},
        {"id": "m-2", "role": "assistant", "content": "final answer"},
    ]
    links = [
        AgUiSnapshotMessageLink(message_id="m-1", physical_run_id=str(first_id)),
        AgUiSnapshotMessageLink(message_id="m-2", physical_run_id=str(resume_id)),
    ]
    _attach_connection_skipped(
        messages,
        links,
        _skipped_by_run({first_id: interrupted, resume_id: resumed}),
        unit_context(TEST_USER_ID),
        can_view_config=True,
    )

    shown = links[1].connection_skipped or []
    assert sorted(tuple(item["tool_names"]) for item in shown) == [
        ("Search",),
        ("a",),
        ("slack_post",),
    ]


async def _interrupted_parent(monkeypatch: pytest.MonkeyPatch) -> tuple[uuid.UUID, uuid.UUID]:
    """A parent run whose subagent is refused for ``a`` and ``slack_post`` before the
    parent stops at an interrupt."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    _interrupting(monkeypatch, True)
    conversation_id, first_id = await _seed_run()
    interrupted = await _execute(conversation_id, first_id)
    assert interrupted.status == "interrupted"
    _interrupting(monkeypatch, False)
    return conversation_id, first_id


async def _shown_under(
    conversation_id: uuid.UUID, messages: list[tuple[uuid.UUID, str, str]]
) -> dict[str, list[tuple[str, ...]]]:
    """The skipped tools the snapshot shows under each message of ``messages``
    (run, role, text), for the conversation's runs."""
    async with TestSession() as db:
        runs = {
            run.id: run
            for run in await db.scalars(
                select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
            )
        }
    wire = [
        {"id": f"m-{index}", "role": role, "content": text}
        for index, (_run, role, text) in enumerate(messages)
    ]
    links = [
        AgUiSnapshotMessageLink(message_id=f"m-{index}", physical_run_id=str(run_id))
        for index, (run_id, _role, _text) in enumerate(messages)
    ]
    _attach_connection_skipped(
        wire, links, _skipped_by_run(runs), unit_context(TEST_USER_ID), can_view_config=True
    )
    return {
        link.message_id: sorted(tuple(item["tool_names"]) for item in link.connection_skipped)
        for link in links
        if link.connection_skipped
    }


REFUSED_AND_STARTED = [("Search",), ("a",), ("slack_post",)]


async def test_an_interrupted_parent_never_resumed_shows_the_refusals_under_its_own_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, first_id = await _interrupted_parent(monkeypatch)
    _, later_id = await _seed_run(conversation_id)
    later = await _execute(conversation_id, later_id, refuses=False)
    assert later.status == "completed"

    shown = await _shown_under(
        conversation_id,
        [(first_id, "assistant", "Let me ask Slack."), (later_id, "assistant", "next answer")],
    )

    assert shown == {"m-0": REFUSED_AND_STARTED, "m-1": [("Search",)]}


async def test_a_resume_that_cancels_the_interrupt_leaves_the_refusals_under_the_parents_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The card's and the wait's cancel send a resume with a cancel decision: it completes
    with tool results only, no answer."""
    conversation_id, first_id = await _interrupted_parent(monkeypatch)
    _, resume_id = await _seed_run(conversation_id, resumes=first_id)
    resumed = await _execute(conversation_id, resume_id, refuses=False)
    assert resumed.status == "completed"

    shown = await _shown_under(
        conversation_id,
        [(first_id, "assistant", "Let me ask Slack."), (resume_id, "tool", "cancelled")],
    )

    assert shown == {"m-0": REFUSED_AND_STARTED}


async def test_a_resume_canceled_before_it_answers_leaves_the_refusals_under_the_parents_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, first_id = await _interrupted_parent(monkeypatch)
    _, resume_id = await _seed_run(conversation_id, resumes=first_id)
    async with TestSession() as db:
        queued = await db.get(ConversationRun, resume_id)
        assert queued is not None
        await conversation_run_service.request_cancel_run(db, queued)
        await db.commit()
    canceled = await _execute(conversation_id, resume_id, refuses=False)
    assert canceled.status == "canceled"

    shown = await _shown_under(conversation_id, [(first_id, "assistant", "Let me ask Slack.")])

    assert shown == {"m-0": REFUSED_AND_STARTED}


async def test_the_refusals_show_once_under_the_answer_of_the_resume_that_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, first_id = await _interrupted_parent(monkeypatch)
    _, resume_id = await _seed_run(conversation_id, resumes=first_id)
    messages = [
        (first_id, "assistant", "Let me ask Slack."),
        (resume_id, "assistant", "final answer"),
    ]

    assert await _shown_under(conversation_id, messages) == {
        "m-0": REFUSED_AND_STARTED,
        "m-1": [("Search",)],
    }

    await _execute(conversation_id, resume_id, refuses=False)

    assert await _shown_under(conversation_id, messages) == {
        "m-0": [("Search",)],
        "m-1": REFUSED_AND_STARTED,
    }


async def test_an_owner_fixable_subagent_refusal_reaches_the_parent_as_the_owners_to_fix() -> None:
    ledger = Ledger()
    ledger.states["c1"] = CredentialState("expired", OTHER, "mcp_oauth2")
    middleware = [
        guard(
            ledger,
            mode="refuse",
            guarded={"a": replace(guarded("a", "c1"), resource_id=DRIVE)},
            notify_connection_owners=False,
        )
    ]
    seen: list[dict[str, Any]] = []
    with watch_refused_connections(seen):
        result = await run_graph([calls("a"), DONE], [plain_tool(ledger, "a")], middleware).start()

    assert isinstance(tool_messages(result)["call-a"].content, str)
    [req] = seen
    assert (req["fixable_by"], req["tool_names"], req["required"]) == ("owner", ["a"], False)
    shown = requirements.to_public(req, viewer_user_id=ME, can_view_config=False)
    assert (shown["fixable_by"], shown["reason"]) == ("owner", "owner_repair")


def _refused(fixable_by: str, *tools: str) -> dict[str, Any]:
    return requirements.from_guard_item(
        {
            "resource_type": "mcp_server",
            "resource_id": "srv-1",
            "resource_name": "Slack",
            "tool_names": list(tools),
            "credential_id": "cred-1",
            "fixable_by": fixable_by,
            "connect": {"kind": "oauth"},
            "required": False,
        },
        requester_user_id=TEST_USER_ID,
        reason="expired",
    )


def _shown(run: ConversationRun) -> list[dict[str, Any]]:
    links = [AgUiSnapshotMessageLink(message_id="m-1", physical_run_id=str(run.id))]
    _attach_connection_skipped(
        [{"id": "m-1", "role": "assistant", "content": "answer"}],
        links,
        _skipped_by_run({run.id: run}),
        unit_context(TEST_USER_ID),
        can_view_config=True,
    )
    return links[0].connection_skipped or []


def test_the_callers_and_the_owners_refusals_for_one_server_both_stay() -> None:
    run = ConversationRun(id=uuid.uuid4(), metadata_json={})

    requirements.record_refused(
        run, [_refused("me", "slack_post"), _refused("owner", "slack_read")]
    )

    shown = {item["fixable_by"]: item for item in _shown(run)}
    assert set(shown) == {"me", "owner"}
    assert shown["me"]["connect"]["kind"] == "oauth"
    assert shown["owner"]["reason"] == "owner_repair"


def test_a_refusal_for_a_server_left_out_with_a_substitute_still_shows() -> None:
    substituted = {
        **STARTED,
        "resource": {"type": "mcp_server", "id": "srv-1", "name": "Slack"},
        "tool_names": ["slack_post"],
        "reason": "expired",
        "fixable_by": "me",
        "connect": {"kind": "oauth"},
        requirements.SUBSTITUTE_KEY: {
            "mcp_server_name": "Slack",
            "tools": [{"mcp_tool_id": "t-1", "mcp_tool_name": "slack_post"}],
        },
    }
    owners = ConversationRun(
        id=uuid.uuid4(),
        metadata_json={requirements.SKIPPED_KEY: [substituted], GUARD_PIN_KEY: True},
    )
    callers = ConversationRun(
        id=uuid.uuid4(),
        metadata_json={requirements.SKIPPED_KEY: [dict(substituted)], GUARD_PIN_KEY: True},
    )
    assert _shown(owners) == []

    requirements.record_refused(owners, [_refused("owner", "slack_post")])
    requirements.record_refused(callers, [_refused("me", "slack_post")])

    assert [(item["fixable_by"], item["tool_names"]) for item in _shown(owners)] == [
        ("owner", ["slack_post"])
    ]
    assert [(item["fixable_by"], item["tool_names"]) for item in _shown(callers)] == [
        ("me", ["slack_post"])
    ]


def test_a_refusal_for_a_tool_the_run_already_left_out_keeps_the_stored_item() -> None:
    run = ConversationRun(metadata_json={requirements.SKIPPED_KEY: [STARTED]})
    again = {**STARTED, "reason": "expired", "tool_names": ["Search"]}
    again.pop(requirements.LEFT_OUT_BY_KEY)
    fresh = {**again, "resource": {"type": "mcp_server", "id": "srv-2", "name": "Slack"}}

    requirements.record_refused(run, [again, fresh])

    assert (run.metadata_json or {})[requirements.SKIPPED_KEY] == [STARTED, fresh]


def test_the_snapshot_shows_a_refused_subagent_tool_under_the_parents_last_answer() -> None:
    refused = requirements.from_guard_item(
        {
            "resource_type": "mcp_server",
            "resource_id": "srv-1",
            "resource_name": "Slack",
            "tool_names": ["slack_post"],
            "credential_id": "cred-1",
            "fixable_by": "me",
            "connect": {"kind": "oauth"},
            "required": False,
        },
        requester_user_id=TEST_USER_ID,
        reason="expired",
    )
    run = ConversationRun(id=uuid.uuid4(), metadata_json={requirements.SKIPPED_KEY: [refused]})
    run_id = str(run.id)
    messages = [
        {"id": "m-1", "role": "assistant", "content": "first"},
        {"id": "m-2", "role": "assistant", "content": "answer"},
    ]
    links = [
        AgUiSnapshotMessageLink(message_id="m-1", physical_run_id=run_id),
        AgUiSnapshotMessageLink(message_id="m-2", physical_run_id=run_id),
    ]

    _attach_connection_skipped(
        messages,
        links,
        _skipped_by_run({run.id: run}),
        unit_context(TEST_USER_ID),
        can_view_config=False,
    )

    assert links[0].connection_skipped is None
    [shown] = links[1].connection_skipped or []
    assert (shown["reason"], shown["phase"], shown["required"]) == ("expired", "in_run", False)
    assert (shown["fixable_by"], shown["tool_names"]) == ("me", ["slack_post"])
    assert "subject_user_id" not in shown
