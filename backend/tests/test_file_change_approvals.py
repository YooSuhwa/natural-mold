"""A run nobody watches writes its own files freely and asks before it changes others.

Each test builds the agent as a run does (``_prepare_agent``: the real policy, approval
settings, guardrails and file backend) with a fake model, then looks at the file on disk and
at who was asked. A second build on the same checkpoint stands for another worker.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.prepared_run_input_policy import PreparedRunUnsupportedError
from app.agent_runtime.prepared_subagent_catalog import ACTOR_ID_KEY
from app.agent_runtime.runtime_component_builder import _runtime_preparation_bindings
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import resolve_runtime_policy
from app.approvals import recording, service
from app.approvals.asked_calls import asked_cards_scope, load_asked_cards
from app.approvals.file_changes import FILE_TOOLS, FileChangeGate, with_saved_asks
from app.approvals.tool_modes import plan_for
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.guardrails.tool_risk import ToolPolicy, policy_from_actions
from app.models import ApprovalGrant, ApprovalRequest, ConversationRun
from app.models.audit_event import AuditEvent
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_guardrail_approval import RULES
from tests.test_guardrail_pseudonyms import NAME, PROMPT, _people
from tests.test_guardrail_tool_risk import ToolRecordingModel

pytestmark = pytest.mark.usefixtures("db", "concurrent_sqlite_sessions")

STORED: dict[str, Any] = {"version": 1}
RELAXABLE = {"write_internal": "approval_relaxable"}
APPROVE = {"type": "approve"}
REJECT = {"type": "reject"}
DONE = AIMessage(content="끝")


def _calls(*calls: tuple[str, dict[str, Any]]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex}", "type": "tool_call"}
            for name, args in calls
        ],
    )


def _delegate(*replies: AIMessage) -> list[AIMessage]:
    task = ("task", {"description": "파일 작업", "subagent_type": "general-purpose"})
    return [_calls(task), *replies, DONE]


@dataclass
class Conversation:
    """One conversation's files and checkpoint, across runs and workers."""

    monkeypatch: pytest.MonkeyPatch
    data: Path
    db: AsyncSession
    thread: str
    agent_id: uuid.UUID
    previous: ConversationRun | None = None
    run_source: str = "CHAT"
    graph: Any = None
    config: Any = None

    @property
    def folder(self) -> Path:
        return self.data / "conversations" / self.thread

    def put(self, name: str, text: str) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(text)
        return self.folder / name

    def text(self, name: str) -> str | None:
        file = self.folder / name
        return file.read_text() if file.exists() else None

    def write(self, name: str, text: str) -> tuple[str, dict[str, Any]]:
        return "write_file", {"file_path": self.path(name), "content": text}

    def edit(self, name: str, old: str, new: str) -> tuple[str, dict[str, Any]]:
        args = {"file_path": self.path(name), "old_string": old, "new_string": new}
        return "edit_file", args

    def path(self, name: str) -> str:
        return f"/conversations/{self.thread}/{name}"

    def cfg(
        self,
        mode: str,
        *,
        policy: Mapping[str, Any] | None = None,
        company: Mapping[str, str] | None = None,
        always_ask: frozenset[str] = frozenset(),
        company_tools: Mapping[str, ToolPolicy] | None = None,
        path: str = "trigger",
        **extra: Any,
    ) -> AgentConfig:
        cfg = AgentConfig(
            org_context=unit_context(TEST_USER_ID),
            provider="openai",
            model_name="synthetic",
            api_key=None,
            base_url=None,
            system_prompt="파일을 다룹니다.",
            tools_config=[],
            thread_id=self.thread,
            user_id=str(TEST_USER_ID),
            agent_id=str(self.agent_id),
            tool_risk=policy_from_actions(company, always_ask, company_tools),
            run_path="chat" if mode == "chat" else path,  # type: ignore[arg-type]
            **extra,
        )
        if policy is not None:
            cfg.runtime_policy = resolve_runtime_policy(policy)
        if mode in ("wait", "block"):
            cfg.unattended_approval = mode  # type: ignore[assignment]
        return cfg

    def offer(self, model: Any) -> None:
        self.monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])

    async def build(
        self, mode: str, replies: list[AIMessage], *, model: Any = None, **settings: Any
    ) -> None:
        """``resumed``: the run as an approval resumes it, built the way a chat is.

        A random message ID can read as a phone number to a protected chat, so each reply
        gets one that cannot."""
        named = [r.model_copy(update={"id": str(new_model_call_id())}) for r in replies]
        model = model or ToolRecordingModel(responses=[*named], offered=[])
        self.offer(model)
        cfg = self.cfg(mode, **settings)
        self.run_source = cfg.run_path.upper()
        self.graph, _, self.config = await builder._prepare_agent(
            cfg,
            messages_history=[],
            run_id=str(uuid.uuid4()),
            is_trigger_mode=mode in ("wait", "block"),
        )

    async def run(
        self, mode: str, replies: list[AIMessage], *, prompt: str = "해줘", **settings: Any
    ) -> list[str]:
        await self.build(mode, [*replies, DONE], **settings)
        return await self._go({"messages": [HumanMessage(prompt)]})

    async def resume(self, *decisions: Mapping[str, Any]) -> list[str]:
        return await self._go(Command(resume={"decisions": list(decisions)}))

    async def _go(self, given: Any) -> list[str]:
        parent = self.previous if isinstance(given, Command) else None
        config = self.config["configurable"]
        if parent and config["moldy_run_id"] == str(parent.id):
            config["moldy_run_id"] = str(uuid.uuid4())
        run = ConversationRun(
            id=uuid.UUID(config["moldy_run_id"]),
            conversation_id=uuid.UUID(self.thread),
            agent_id=self.agent_id,
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            user_id=TEST_USER_ID,
            source="resume" if parent else "chat",
            run_source=parent.run_source if parent else self.run_source,
            parent_run_id=parent.id if parent else None,
            status="running",
            is_active=True,
        )
        self.db.add(run)
        if parent:
            assert parent.interrupt_id
            await self.db.flush()
            await recording.claim_resume(
                self.db,
                parent_run_id=parent.id,
                responses={parent.interrupt_id: given.resume},
                actor_id=TEST_USER_ID,
                resumed_run_id=run.id,
            )
        await self.db.commit()

        cards = (
            await load_asked_cards(self.db, self.thread, unit_context(TEST_USER_ID))
            if parent
            else ()
        )
        with asked_cards_scope(cards):
            await self.graph.ainvoke(given, self.config, durability="sync")
        state = await self.graph.aget_state(self.config, subgraphs=True)
        waiting = [i for task in state.tasks for i in task.interrupts]
        run.is_active = False
        run.status = "interrupted" if waiting else "completed"
        if waiting:
            run.interrupt_id = waiting[0].id
            await service.record_pending(
                self.db,
                run,
                [service.PendingInterrupt(i.id, i.value) for i in waiting],
                origin=service.RunOrigin(),
            )
        await self.db.commit()
        self.previous = run
        return [action["name"] for i in waiting for action in i.value["action_requests"]]

    async def results(self) -> list[ToolMessage]:
        state = await self.graph.aget_state(self.config)
        return [m for m in state.values["messages"] if isinstance(m, ToolMessage)]


@pytest.fixture
async def conversation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db: AsyncSession
) -> Conversation:
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.checkpointer._checkpointer", MemorySaver())
    thread = await seed_conversation(db)
    assert thread.agent_id
    return Conversation(monkeypatch, tmp_path, db, str(thread.id), thread.agent_id)


def _helper(replies: list[AIMessage], interrupt_on: dict[str, Any] | None) -> dict[str, Any]:
    """A subagent somebody set up, as ``build_subagents_config`` hands it to the run."""
    spec: dict[str, Any] = {
        "name": "helper",
        "description": "파일을 다룹니다",
        "system_prompt": "파일을 다룹니다.",
        "model": ToolRecordingModel(responses=[*replies], offered=[]),
        "tools": [],
        ACTOR_ID_KEY: str(uuid.uuid4()),
    }
    return spec if interrupt_on is None else {**spec, "interrupt_on": interrupt_on}


def _by(who: str, *replies: AIMessage) -> list[AIMessage]:
    return _delegate(*replies) if who == "subagent" else list(replies)


@pytest.mark.parametrize(
    ("mode", "policy"),
    [("chat", None), ("wait", None), ("block", None), ("wait", STORED), ("block", STORED)],
    ids=["chat", "wait", "block", "wait-stored-policy", "block-stored-policy"],
)
@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("tool", ["edit_file", "write_file"])
async def test_changing_a_file_that_was_there_needs_a_person(
    conversation: Conversation, tool: str, mode: str, who: str, policy: Any
) -> None:
    conversation.put("report.md", "원래 내용")
    call = {
        "edit_file": conversation.edit("report.md", "원래", "바뀐"),
        "write_file": conversation.write("report.md", "바뀐 내용"),
    }[tool]

    asked = await conversation.run(mode, _by(who, _calls(call)), policy=policy)

    assert asked == ([] if mode == "block" else [tool])
    assert conversation.text("report.md") == "원래 내용"


@pytest.mark.parametrize("policy", [None, STORED], ids=["no-policy", "stored-policy"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_a_run_writes_new_files_and_keeps_working_on_them(
    conversation: Conversation, mode: str, who: str, policy: Any
) -> None:
    replies = _by(
        who,
        _calls(conversation.write("new.md", "초안")),
        _calls(conversation.edit("new.md", "초안", "수정본")),
        _calls(conversation.write("new.md", "최종본")),
    )

    assert await conversation.run(mode, replies, policy=policy) == []

    assert conversation.text("new.md") == "최종본"


@pytest.mark.parametrize("first", ["agent", "subagent"])
@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_an_agent_and_its_subagent_share_the_files_of_the_run(
    conversation: Conversation, mode: str, first: str
) -> None:
    write = _calls(conversation.write("new.md", "초안"))
    edit = _calls(conversation.edit("new.md", "초안", "수정본"))
    replies = [write, *_delegate(edit)] if first == "agent" else [*_delegate(write)[:-1], DONE]
    if first == "subagent":
        replies = [*_delegate(write), edit]

    assert await conversation.run(mode, replies) == []

    assert conversation.text("new.md") == "수정본"


async def test_the_blocked_agent_learns_that_a_new_file_is_possible(
    conversation: Conversation,
) -> None:
    conversation.put("report.md", "원래 내용")

    await conversation.run("block", [_calls(conversation.write("report.md", "바뀐 내용"))])

    [result] = await conversation.results()
    body = json.loads(str(result.content))
    assert result.status == "error" and body["status"] == "blocked" and body["tool"] == "write_file"
    assert body["required_approval"] is True and "새 파일" in body["reason"]


def _saved(asks: Any) -> list[dict[str, Any]]:
    interrupt_on = {"write_file": asks, "edit_file": asks}
    return [{"type": "human_in_the_loop", "params": {"interrupt_on": interrupt_on}}]


def _tools(mode: str) -> dict[str, Any]:
    tools = {f"builtin:{name}": {"mode": mode} for name in FILE_TOOLS}
    return {"version": 1, "tool_approval": {"tools": tools}}


def _company(*allowed: str) -> dict[str, ToolPolicy]:
    policy = ToolPolicy(allowed=frozenset(allowed))  # type: ignore[arg-type]
    return {f"builtin:{name}": policy for name in FILE_TOOLS}


CHAT_AUTO = {"version": 1, "tool_approval": {"paths": {"chat": "auto"}}}
CHAT_SETTINGS: dict[str, dict[str, Any]] = {
    "nothing-saved": {},
    "saved-policy": {"policy": STORED},
    "another-tool-set": {
        "policy": {"version": 1, "tool_approval": {"tools": {"mail": {"mode": "always"}}}},
    },
    "automatic": {"policy": CHAT_AUTO, "company": RELAXABLE},
    "automatic-below-the-company": {"policy": CHAT_AUTO},
    "tools-automatic": {"policy": _tools("never"), "company": RELAXABLE},
    "tools-always": {"policy": _tools("always"), "company": {"write_internal": "allow"}},
    "company-allows": {"policy": STORED, "company": {"write_internal": "allow"}},
    "company-allows-no-policy": {"company": {"write_internal": "allow"}},
    "company-relaxable": {"policy": STORED, "company": RELAXABLE},
    "company-always": {
        "policy": STORED,
        "company": {"write_internal": "allow"},
        "always_ask": frozenset({"builtin:write_file", "builtin:edit_file"}),
    },
    "company-tool-automatic": {"policy": STORED, "company_tools": _company("never")},
    "company-tool-always": {"policy": STORED, "company_tools": _company("always")},
    "allowed-in-this-chat": {
        "policy": STORED,
        "company": RELAXABLE,
        "tool_grants": frozenset({"builtin:write_file", "builtin:edit_file"}),
    },
    "saved-to-ask": {"policy": STORED, "middleware_configs": _saved(True)},
    "saved-to-ask-company-allows": {
        "company": {"write_internal": "allow"},
        "middleware_configs": _saved(True),
    },
    "saved-not-to-ask": {"policy": STORED, "middleware_configs": _saved(False)},
    "saved-not-to-ask-no-policy": {"middleware_configs": _saved(False)},
}


@pytest.mark.parametrize("setting", CHAT_SETTINGS)
@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("tool", ["edit_file", "write_file", "new"])
async def test_a_chat_asks_before_files_as_the_settings_say(
    conversation: Conversation, tool: str, who: str, setting: str
) -> None:
    """The settings page and the run read the same decision, for new files as well. What was
    allowed in the conversation counts for the agent alone."""
    conversation.put("report.md", "원래 내용")
    call = {
        "edit_file": conversation.edit("report.md", "원래", "바뀐"),
        "write_file": conversation.write("report.md", "바뀐 내용"),
        "new": conversation.write("new.md", "바뀐 내용"),
    }[tool]
    settings = CHAT_SETTINGS[setting]
    if who == "subagent":
        settings = {name: value for name, value in settings.items() if name != "tool_grants"}
    plan = plan_for(conversation.cfg("chat", **settings))
    assert plan is not None
    shown = plan.decide(call[0]).kind

    asked = await conversation.run("chat", _by(who, _calls(call)), **CHAT_SETTINGS[setting])

    assert asked == ([call[0]] if shown == "ask" else [])
    written = conversation.text("new.md" if tool == "new" else "report.md")
    assert (written == "바뀐 내용") is (shown != "ask")


@pytest.mark.parametrize("mode", ["chat", "wait", "block"])
@pytest.mark.parametrize("policy", [None, STORED], ids=["no-policy", "stored-policy"])
async def test_a_subagent_with_its_own_settings_needs_a_person_too(
    conversation: Conversation, policy: Any, mode: str
) -> None:
    conversation.put("report.md", "원래 내용")
    child = conversation.cfg("chat", policy=policy)
    child.run_path = "subagent"
    conversation.offer(ToolRecordingModel(responses=[], offered=[]))
    own = await builder._prepare_runtime_components(
        child,
        is_trigger_mode=mode != "chat",
        include_ask_user=False,
        include_agent_memory_file=False,
    )
    edit = _calls(conversation.edit("report.md", "원래", "바뀐"))
    helper = _helper([edit, DONE], own.interrupt_on)
    task = _calls(("task", {"description": "파일 작업", "subagent_type": "helper"}))

    asked = await conversation.run(mode, [task], policy=policy, subagents_config=[helper])

    assert asked == ([] if mode == "block" else ["edit_file"])
    assert conversation.text("report.md") == "원래 내용"


async def test_a_file_of_an_earlier_run_was_there(conversation: Conversation) -> None:
    await conversation.run("wait", [_calls(conversation.write("report.md", "월요일"))])

    asked = await conversation.run("wait", [_calls(conversation.write("report.md", "화요일"))])

    assert asked == ["write_file"] and conversation.text("report.md") == "월요일"


async def test_a_file_somebody_else_changed_is_no_longer_the_runs_own(
    conversation: Conversation,
) -> None:
    conversation.put("old.md", "원래")
    pause = _calls(conversation.edit("old.md", "원래", "바뀐"))
    edit = _calls(conversation.edit("new.md", "초안", "수정본"))
    replies = [_calls(conversation.write("new.md", "초안")), pause, edit]
    assert await conversation.run("wait", replies) == ["edit_file"]
    conversation.put("new.md", "사람이 고친 초안")

    assert await conversation.resume(APPROVE) == ["edit_file"]

    assert conversation.text("old.md") == "바뀐"
    assert conversation.text("new.md") == "사람이 고친 초안"


@pytest.mark.parametrize("mode", ["wait", "resumed"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
async def test_another_worker_goes_on_with_the_same_answers(
    conversation: Conversation, mode: str, who: str
) -> None:
    """The answer resumes a graph built anew: it asks for the same calls, runs the approved
    one once and still knows the run's own files."""
    conversation.put("old.md", "하나")
    first = _by(
        who,
        _calls(conversation.write("new.md", "초안")),
        _calls(
            conversation.write("second.md", "둘째"),
            conversation.edit("old.md", "하나", "하나 둘"),
        ),
    )
    assert await conversation.run("wait", first) == ["edit_file"]
    later = [_calls(conversation.edit("new.md", "초안", "수정본")), DONE, DONE]
    await conversation.build(mode, later)

    assert await conversation.resume(APPROVE) == []

    assert conversation.text("old.md") == "하나 둘"
    assert conversation.text("second.md") == "둘째"
    assert conversation.text("new.md") == "수정본"


@pytest.mark.parametrize("mode", ["wait", "resumed"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("path", ["trigger", "api", "workflow"])
async def test_one_answer_settles_the_calls_it_was_given_for(
    conversation: Conversation, path: str, who: str, mode: str
) -> None:
    """Each call of the answer runs or is turned down as decided, and nothing asks twice."""
    for name in ("one.md", "two.md", "three.md"):
        conversation.put(name, "원래")
    calls = _calls(
        conversation.edit("one.md", "원래", "하나"),
        conversation.edit("two.md", "원래", "둘"),
        conversation.edit("three.md", "원래", "셋"),
    )
    asked = await conversation.run("wait", _by(who, calls), path=path)
    assert asked == ["edit_file"] * 3
    name, args = conversation.edit("three.md", "원래", "사람이 고친 셋")
    edited = {"type": "edit", "edited_action": {"name": name, "args": args}}
    await conversation.build(mode, [DONE, DONE], path=path)

    assert await conversation.resume(APPROVE, REJECT, edited) == []

    texts = [conversation.text(name) for name in ("one.md", "two.md", "three.md")]
    assert texts == ["하나", "원래", "사람이 고친 셋"]


@pytest.mark.parametrize("mode", ["wait", "resumed"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
async def test_the_next_change_of_an_approved_file_asks_again(
    conversation: Conversation, who: str, mode: str
) -> None:
    """An approval is for the one change a person saw."""
    conversation.put("report.md", "원래")
    first = _calls(conversation.edit("report.md", "원래", "승인한 내용"))
    assert await conversation.run("wait", _by(who, first)) == ["edit_file"]
    second = _calls(conversation.edit("report.md", "승인한 내용", "다음 내용"))
    await conversation.build(mode, [second, DONE, DONE])

    assert await conversation.resume(APPROVE) == ["edit_file"]

    assert conversation.text("report.md") == "승인한 내용"


@pytest.mark.parametrize("tool", ["edit_file", "write_file"])
@pytest.mark.parametrize("mode", ["wait", "resumed"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
async def test_an_approval_ends_when_somebody_else_changes_the_file(
    conversation: Conversation, who: str, mode: str, tool: str
) -> None:
    conversation.put("report.md", "원래")
    call = {
        "edit_file": conversation.edit("report.md", "원래", "바뀐"),
        "write_file": conversation.write("report.md", "바뀐"),
    }[tool]
    assert await conversation.run("wait", _by(who, _calls(call))) == [tool]
    conversation.put("report.md", "원래 내용을 사람이 고침")
    await conversation.build(mode, [_calls(call), DONE, DONE])

    assert await conversation.resume(APPROVE) == [tool]

    assert conversation.text("report.md") == "원래 내용을 사람이 고침"
    assert await conversation.resume(APPROVE) == []
    assert "바뀐" in (conversation.text("report.md") or "")


@pytest.mark.parametrize("mode", ["wait", "resumed"])
async def test_a_run_an_earlier_version_paused_still_goes_on(
    conversation: Conversation, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """It waits on Deep Agents' own approval step, so it asks once more and then runs."""
    conversation.put("report.md", "원래")
    edit = _calls(conversation.edit("report.md", "원래", "바뀐"))
    with monkeypatch.context() as earlier:
        earlier.setattr(
            "app.agent_runtime.deep_agent_factory.keep_approval_step",
            lambda middleware, *_args, **_kwargs: list(middleware),
        )
        assert await conversation.run("wait", [edit]) == ["edit_file"]
    await conversation.build(mode, [DONE])

    assert await conversation.resume(APPROVE) == ["edit_file"]
    assert conversation.text("report.md") == "원래"
    assert await conversation.resume(APPROVE) == []

    assert conversation.text("report.md") == "바뀐"


@pytest.mark.parametrize("mode", ["wait", "resumed"])
async def test_a_rejection_holds_although_the_file_is_gone_by_then(
    conversation: Conversation, mode: str
) -> None:
    conversation.put("report.md", "원래")
    write = _calls(conversation.write("report.md", "바뀐"))
    assert await conversation.run("wait", [write]) == ["write_file"]
    (conversation.folder / "report.md").unlink()
    await conversation.build(mode, [DONE])

    assert await conversation.resume(REJECT) == []

    assert conversation.text("report.md") is None


async def test_a_call_paused_without_a_saved_decision_still_asks(
    conversation: Conversation,
) -> None:
    """A run that an earlier version paused has no decision saved with its call."""
    from app.approvals import file_changes

    write = _calls(conversation.write("new.md", "초안"))
    with pytest.MonkeyPatch.context() as earlier:
        step = file_changes.FileApprovalStep

        async def undecided(self: Any, request: Any, handler: Callable[[Any], Any]) -> Any:
            return await handler(request)

        earlier.setattr(step, "awrap_model_call", undecided)
        assert await conversation.run("wait", [write]) == ["write_file"]
    await conversation.build("resumed", [DONE])

    assert await conversation.resume(REJECT) == []

    assert conversation.text("new.md") is None


async def test_a_file_that_appears_before_the_write_is_kept(
    conversation: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody was asked about a call that would have made a new file."""
    run = FileChangeGate.awrap_tool_call

    async def after_somebody_else(self: Any, request: Any, handler: Any) -> Any:
        conversation.put("report.md", "그 사이에 생긴 내용")
        return await run(self, request, handler)

    monkeypatch.setattr(FileChangeGate, "awrap_tool_call", after_somebody_else)

    asked = await conversation.run("wait", [_calls(conversation.write("report.md", "새 내용"))])

    assert asked == [] and conversation.text("report.md") == "그 사이에 생긴 내용"
    [result] = await conversation.results()
    assert json.loads(str(result.content))["status"] == "blocked"


@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("mode", ["wait", "block"])
@pytest.mark.parametrize("run_path", ["trigger", "api", "workflow"])
async def test_a_path_set_to_automatic_changes_files_without_asking(
    conversation: Conversation, run_path: str, mode: str, who: str
) -> None:
    conversation.put("report.md", "원래 내용")
    policy = {"version": 1, "tool_approval": {"paths": {run_path: "auto"}}}
    edit = _calls(conversation.edit("report.md", "원래", "바뀐"))

    asked = await conversation.run(
        mode, _by(who, edit), policy=policy, company=RELAXABLE, path=run_path
    )

    assert asked == [] and conversation.text("report.md") == "바뀐 내용"


CONTENT_HAS_NUMBER = {
    "all": [{"source": "args", "path": "/content", "op": "contains", "value": "900101"}]
}


def _write_file(setting: Mapping[str, Any]) -> dict[str, Any]:
    return {"version": 1, "tool_approval": {"tools": {"builtin:write_file": dict(setting)}}}


ALWAYS: dict[str, dict[str, Any]] = {
    "tool-setting": {"policy": _write_file({"mode": "always"})},
    "tool-setting-relaxable": {
        "policy": _write_file({"mode": "always"}),
        "company": RELAXABLE,
    },
    "tool-setting-company-allows": {
        "policy": _write_file({"mode": "always"}),
        "company": {"write_internal": "allow"},
    },
    "tool-condition-company-allows": {
        "policy": _write_file({"mode": "when", "rule": CONTENT_HAS_NUMBER}),
        "company": {"write_internal": "allow"},
    },
    "tool-condition": {"policy": _write_file({"mode": "when", "rule": CONTENT_HAS_NUMBER})},
    "tool-condition-relaxable": {
        "policy": _write_file({"mode": "when", "rule": CONTENT_HAS_NUMBER}),
        "company": RELAXABLE,
    },
    "saved-before-settings": {
        "middleware_configs": [
            {"type": "human_in_the_loop", "params": {"interrupt_on": {"write_file": True}}}
        ]
    },
    "saved-like-the-default": {
        "middleware_configs": [
            {
                "type": "human_in_the_loop",
                "params": {
                    "interrupt_on": {"write_file": {"allowed_decisions": ["approve", "reject"]}}
                },
            }
        ]
    },
    "company-always": {"always_ask": frozenset({"builtin:write_file"})},
    "company-never-automatic": {
        "company_tools": {"builtin:write_file": ToolPolicy(allowed=frozenset({"always", "when"}))}
    },
    "guardrail": {"guardrail_rules": RULES, "guardrail_resolved": True},
}


@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("mode", ["chat", "wait", "block"])
@pytest.mark.parametrize("setting", ALWAYS)
async def test_an_approval_set_for_the_tool_holds_for_new_files(
    conversation: Conversation, setting: str, mode: str, who: str
) -> None:
    write = _calls(conversation.write("new.md", "주민번호 900101-1234568"))

    asked = await conversation.run(mode, _by(who, write), **ALWAYS[setting])

    assert asked == ([] if mode == "block" else ["write_file"])
    assert conversation.text("new.md") is None


@pytest.mark.parametrize("saved", [True, {"allowed_decisions": ["approve", "reject"]}])
@pytest.mark.parametrize("mode", ["wait", "block"])
async def test_an_approval_saved_on_a_subagent_holds_for_its_new_files(
    conversation: Conversation, mode: str, saved: Any
) -> None:
    stored = [{"type": "human_in_the_loop", "params": {"interrupt_on": {"write_file": saved}}}]
    policy = _runtime_preparation_bindings().build_interrupt_on_policy(
        stored, [], include_ask_user=False, is_trigger_mode=False
    )
    write = _calls(conversation.write("new.md", "초안"))
    helper = _helper([write, DONE], with_saved_asks(policy or {}, stored))
    task = _calls(("task", {"description": "파일 작업", "subagent_type": "helper"}))

    asked = await conversation.run(mode, [task], subagents_config=[helper])

    assert asked == (["write_file"] if mode == "wait" else [])
    assert conversation.text("new.md") is None


@pytest.mark.parametrize("name", ["../report.md", "x/../../report.md"])
async def test_a_path_the_tool_refuses_changes_nothing(
    conversation: Conversation, name: str
) -> None:
    conversation.put("report.md", "원래 내용")

    asked = await conversation.run("wait", [_calls(conversation.write(name, "바뀐 내용"))])

    assert asked == [] and conversation.text("report.md") == "원래 내용"


@pytest.mark.parametrize("name", ["./report.md", "x//../report.md", "/report.md"])
async def test_another_spelling_of_the_path_is_the_same_file(
    conversation: Conversation, name: str
) -> None:
    conversation.put("report.md", "원래 내용")

    await conversation.run("wait", [_calls(conversation.write(name, "바뀐 내용"))])

    assert conversation.text("report.md") == "원래 내용"


async def test_two_writes_of_a_new_file_at_once_ask_for_nothing(
    conversation: Conversation,
) -> None:
    """Deep Agents runs only one of them; the other is no change of a file that was there."""
    both = _calls(conversation.write("new.md", "하나"), conversation.write("new.md", "둘"))

    assert await conversation.run("wait", [both]) == []

    assert conversation.text("new.md") in ("하나", "둘")


def _lease(conversation: Conversation, tmp_path: Path, cfg: AgentConfig) -> Any:
    return build_preparation_inputs(
        PreparedRunSources(
            cfg=cfg,
            model=LeaseModelSpec(provider="openai", model_name="synthetic", api_key="fixture"),
            messages_history=[],
            data_dir=conversation.data,
            run_root=tmp_path / "run",
        ),
        bindings=_runtime_preparation_bindings(),
    )


@pytest.mark.parametrize("policy", [None, STORED], ids=["no-policy", "stored-policy"])
async def test_a_lease_starts_only_where_it_cannot_change_a_file(
    conversation: Conversation, tmp_path: Path, policy: Any
) -> None:
    """A lease writes into an empty folder of its own and has nobody to ask."""
    cfg = conversation.cfg("block", policy=policy)

    inputs = _lease(conversation, tmp_path, cfg)

    assert not {"write_file", "edit_file"} & set(inputs.interrupt_on or {})
    conversation.put("report.md", "원래 내용")
    with pytest.raises(PreparedRunUnsupportedError, match="unattended_approval"):
        await asyncio.to_thread(_lease, conversation, tmp_path, cfg)


@pytest.mark.parametrize("policy", [None, STORED], ids=["no-policy", "stored-policy"])
async def test_a_chat_on_a_lease_asks_before_files_too(
    conversation: Conversation, tmp_path: Path, policy: Any
) -> None:
    inputs = _lease(conversation, tmp_path, conversation.cfg("chat", policy=policy))

    assert {name for name in FILE_TOOLS if (inputs.interrupt_on or {}).get(name)} == set(FILE_TOOLS)


@pytest.mark.parametrize("asks", [False, True])
async def test_a_tool_the_company_always_asks_for_never_takes_a_lease(
    conversation: Conversation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asks: bool
) -> None:
    """Whatever its risk level: an MCP tool that only reads can be on the company's list."""
    server = {
        "definition_key": "mcp",
        "name": "lookup",
        "mcp_tool_name": "lookup",
        "mcp_server_url": "https://mcp.example.invalid",
        "mcp_server_id": str(uuid.uuid4()),
        "mcp_tool_metadata": {"readOnlyHint": True},
    }
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", ["https://mcp.example.invalid"])
    listed = frozenset({"lookup"}) if asks else frozenset()
    cfg = conversation.cfg("block", company=RELAXABLE, always_ask=listed)
    cfg.tools_config = [server]

    if asks:
        with pytest.raises(PreparedRunUnsupportedError, match="unattended_approval"):
            _lease(conversation, tmp_path, cfg)
    else:
        assert _lease(conversation, tmp_path, cfg).interrupt_on is None


@pytest.mark.parametrize("mode", ["wait", "block"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
async def test_a_protected_chat_goes_on_with_the_conversation_of_a_run(
    conversation: Conversation, who: str, mode: str
) -> None:
    replies = _by(who, _calls(conversation.write("new.md", "초안")))
    assert await conversation.run(mode, replies) == []
    tenant = unit_context(TEST_USER_ID).tenant_id
    gate = GatePolicy(tenant, "enforce", prohibit_original=True, surface="web_chat")
    edit = _calls(conversation.edit("new.md", "초안", "수정"))

    assert await conversation.run("chat", [edit], conversation_gate=gate) == ["edit_file"]

    assert conversation.text("new.md") == "초안"


async def test_a_file_named_after_a_person_is_recognized_behind_the_pseudonym(
    conversation: Conversation,
) -> None:
    conversation.put(f"{NAME}.md", "원래 내용")
    calls = _calls(
        conversation.write("<<PERSON_1>>.md", "바뀐 내용"),
        conversation.write("<<PERSON_1>>-새 파일.md", "초안"),
    )
    guardrail = {"guardrail_rules": _people(True), "guardrail_resolved": True}

    asked = await conversation.run("wait", [calls], prompt=PROMPT, **guardrail)

    assert asked == ["write_file"]
    assert conversation.text(f"{NAME}.md") == "원래 내용"
    assert await conversation.resume(APPROVE) == []
    assert conversation.text(f"{NAME}.md") == "바뀐 내용"
    assert conversation.text(f"{NAME}-새 파일.md") == "초안"


async def _masked_file_grant(
    conversation: Conversation, expected_value: str, shown_value: str = "<<PERSON_1>>"
) -> ApprovalGrant:
    db, run = conversation.db, conversation.previous
    assert run and run.status == "interrupted"
    state = await conversation.graph.aget_state(conversation.config, subgraphs=True)
    [slot] = [i for task in state.tasks for i in task.interrupts]
    [request] = await db.scalars(select(ApprovalRequest).filter_by(run_id=run.id))
    [grant] = await db.scalars(select(ApprovalGrant).filter_by(approval_request_id=request.id))
    [shown] = request.actions
    field = "new_string" if shown["name"] == "edit_file" else "content"
    assert shown["args"][field] == shown_value
    assert grant.status == "pending"
    assert grant.args_digest == service.digest({**shown["args"], field: expected_value})
    assert request.args_digest == service.args_digest(slot.value)
    audit = await db.scalars(select(AuditEvent.event_metadata).filter_by(target_id=str(request.id)))
    [requested] = audit
    assert requested and requested.get("args_digest") == request.args_digest
    stored = json.dumps([request.actions, slot.value, requested], ensure_ascii=False)
    assert NAME not in stored and "박하늘" not in stored
    return grant


@pytest.mark.parametrize("path", ["chat", "trigger", "api", "workflow"])
@pytest.mark.parametrize("who", ["agent", "subagent"])
async def test_a_saved_file_approval_verifies_the_restored_value_once(
    conversation: Conversation, path: str, who: str
) -> None:
    conversation.put("note.md", "기존 내용")
    call = _calls(conversation.write("note.md", "<<PERSON_1>>"))
    rules = {"guardrail_rules": _people(True), "guardrail_resolved": True}
    mode = "chat" if path == "chat" else "wait"
    assert await conversation.run(mode, _by(who, call), prompt=PROMPT, path=path, **rules) == [
        "write_file"
    ]
    grant = await _masked_file_grant(conversation, NAME)
    assert conversation.text("note.md") == "기존 내용"
    await conversation.build("resumed", [DONE, DONE], path=path, **rules)
    assert await conversation.resume(APPROVE) == []
    assert conversation.text("note.md") == NAME
    await conversation.db.refresh(grant)
    assert conversation.previous and grant.consumed_run_id == conversation.previous.id
    assert grant.status == "consumed"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "changed"])
@pytest.mark.parametrize("decision", [APPROVE, REJECT], ids=["approve", "reject"])
async def test_unverified_restoration_asks_again_with_only_the_pseudonym(
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
    decision: dict[str, str],
) -> None:
    from app.agent_runtime.runtime.connection_guard_order import ProtectedApprovalMiddleware
    from app.guardrails.middleware import Guard

    conversation.put("note.md", "기존 내용")
    call = _calls(conversation.write("note.md", "<<PERSON_1>>"))
    rules = {"guardrail_rules": _people(True), "guardrail_resolved": True}
    with monkeypatch.context() as earlier:
        if legacy:
            original = ProtectedApprovalMiddleware._create_action_and_config

            def old_card(*args: Any, **kw: Any) -> Any:
                action, review = original(*args, **kw)
                review.pop("guarded_arguments", None)
                return action, review

            earlier.setattr(ProtectedApprovalMiddleware, "_create_action_and_config", old_card)
        assert await conversation.run("wait", [call], prompt=PROMPT, **rules) == ["write_file"]
    before = await _masked_file_grant(conversation, "<<PERSON_1>>" if legacy else NAME)
    if not legacy:
        restore = Guard.restore

        async def changed(self: Guard, text: str, *, for_tools: bool = False) -> str:
            if for_tools and text == "<<PERSON_1>>":
                return "박하늘"
            return await restore(self, text, for_tools=for_tools)

        monkeypatch.setattr(Guard, "restore", changed)

    assert await conversation.resume(APPROVE) == ["write_file"]
    assert conversation.text("note.md") == "기존 내용"
    await conversation.db.refresh(before)
    assert (before.status, before.invalid_reason) == ("invalidated", "arguments_changed")
    expected = NAME if legacy else "박하늘"
    next_grant = await _masked_file_grant(conversation, expected)
    assert next_grant.id != before.id and next_grant.tool_call_id == before.tool_call_id
    assert await conversation.resume(decision) == []
    await conversation.db.refresh(next_grant)
    if decision == APPROVE:
        assert conversation.text("note.md") == expected
        assert conversation.previous and next_grant.consumed_run_id == conversation.previous.id
        assert next_grant.status == "consumed"
    else:
        assert conversation.text("note.md") == "기존 내용"
        assert next_grant.status == "rejected" and next_grant.consumed_run_id is None


@pytest.mark.parametrize("mode", ["wait", "resumed"])
async def test_edited_content_keeps_the_pseudonym_through_reapproval(
    conversation: Conversation,
    mode: str,
) -> None:
    conversation.put("note.md", "첫째 둘째")
    call = _calls(conversation.edit("note.md", "첫째", "<<PERSON_1>>"))
    rules = {"guardrail_rules": _people(True), "guardrail_resolved": True}
    assert await conversation.run("wait", [call], prompt=PROMPT, **rules) == ["edit_file"]
    first = await _masked_file_grant(conversation, NAME)
    name, args = conversation.edit("note.md", "둘째", "<<PERSON_1>>")
    await conversation.build(mode, [DONE], **rules)
    assert await conversation.resume(
        {"type": "edit", "edited_action": {"name": name, "args": args}}
    ) == ["edit_file"]
    assert conversation.text("note.md") == "첫째 둘째"
    await conversation.db.refresh(first)
    assert (first.status, first.invalid_reason) == ("invalidated", "arguments_changed")
    renewed = await _masked_file_grant(conversation, NAME)
    assert renewed.id != first.id and renewed.tool_call_id == first.tool_call_id
    await conversation.build("resumed", [DONE], **rules)
    assert await conversation.resume(APPROVE) == []
    assert conversation.text("note.md") == f"첫째 {NAME}"
    await conversation.db.refresh(renewed)
    assert renewed.status == "consumed"
    assert conversation.previous and renewed.consumed_run_id == conversation.previous.id


@pytest.mark.parametrize("mode", ["wait", "resumed"])
async def test_a_block_on_restored_value_prevents_approval_consumption(
    conversation: Conversation,
    mode: str,
) -> None:
    from app.guardrails.rules import Rule, RuleSet

    conversation.put("note.md", "기존 내용")
    shown = PROMPT.replace(NAME, "<<PERSON_1>>")
    call = _calls(conversation.write("note.md", shown))
    people = _people(True)
    assert await conversation.run(
        "wait", [call], prompt=PROMPT, guardrail_rules=people, guardrail_resolved=True
    ) == ["write_file"]
    first = await _masked_file_grant(conversation, PROMPT, shown)
    block = Rule("block", ("kr",), frozenset({"tool_args"}), "block", frozenset({"PERSON"}))
    stricter = RuleSet("people", 2, (*people.rules, block))
    await conversation.build(mode, [DONE], guardrail_rules=stricter, guardrail_resolved=True)
    assert await conversation.resume(APPROVE) == []
    assert conversation.text("note.md") == "기존 내용"
    [result] = await conversation.results()
    assert result.status == "error"
    await conversation.db.refresh(first)
    assert first.consumed_run_id is None


@pytest.mark.parametrize("who", ["agent", "subagent"])
@pytest.mark.parametrize("decision", [APPROVE, REJECT], ids=["approve", "reject"])
async def test_pre24_file_card_restores_only_after_a_new_masked_approval(
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    decision: dict[str, str],
) -> None:
    from langchain.agents.middleware import HumanInTheLoopMiddleware

    from app.agent_runtime.runtime.connection_guard_order import ProtectedApprovalMiddleware
    from app.approvals import grants

    async def old_storage(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    conversation.put("note.md", "기존 내용")
    conversation.put("keep.md", "남긴 내용")
    call = _calls(
        conversation.write("note.md", "<<PERSON_1>>"),
        conversation.write("keep.md", "다른 요청"),
    )
    rules = {"guardrail_rules": _people(True), "guardrail_resolved": True}
    with monkeypatch.context() as earlier:
        earlier.setattr(
            ProtectedApprovalMiddleware,
            "_create_action_and_config",
            HumanInTheLoopMiddleware._create_action_and_config,
        )
        earlier.setattr(grants, "issue", old_storage)
        assert await conversation.run("wait", _by(who, call), prompt=PROMPT, **rules) == [
            "write_file",
            "write_file",
        ]

    db, run = conversation.db, conversation.previous
    assert run and run.status == "interrupted"
    [request] = await db.scalars(select(ApprovalRequest).filter_by(run_id=run.id))
    original = select(ApprovalGrant).filter_by(approval_request_id=request.id)
    assert not await db.scalar(original)
    await conversation.build("resumed", [DONE, DONE], **rules)
    assert await conversation.resume(APPROVE, REJECT) == ["write_file"]
    assert conversation.text("note.md") == "기존 내용"
    assert conversation.text("keep.md") == "남긴 내용"
    first, second = await db.scalars(original.order_by(ApprovalGrant.action_index))
    assert (first.status, first.invalid_reason) == ("invalidated", "arguments_changed")
    assert second.status == "rejected" and second.consumed_run_id is None
    fresh = await _masked_file_grant(conversation, NAME)
    assert fresh.tool_call_id == first.tool_call_id and fresh.tool_call_id != second.tool_call_id
    await conversation.build("resumed", [DONE, DONE], **rules)
    assert await conversation.resume(decision) == []
    assert conversation.text("keep.md") == "남긴 내용"
    await db.refresh(fresh)
    if decision == APPROVE:
        assert conversation.text("note.md") == NAME
        assert conversation.previous and fresh.consumed_run_id == conversation.previous.id
        assert fresh.status == "consumed"
    else:
        assert conversation.text("note.md") == "기존 내용"
        assert fresh.status == "rejected" and fresh.consumed_run_id is None


class _SideBySide(ToolRecordingModel):
    """The agent writes ``a.md`` and sends two helpers: one edits it, one edits
    ``old.md`` and then writes ``b.md``."""

    place: Any = None

    def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
        return ChatResult(generations=[ChatGeneration(message=self._answer(messages))])

    def _answer(self, messages: list[Any]) -> AIMessage:
        [task] = [str(m.content) for m in messages if isinstance(m, HumanMessage)]
        step = len([m for m in messages if isinstance(m, ToolMessage)])
        steps = {
            "해줘": {
                0: [self.place.write("a.md", "초안")],
                1: [
                    ("task", {"description": name, "subagent_type": "general-purpose"})
                    for name in ("a.md", "old.md")
                ],
                3: [self.place.write("a.md", "최종")],
            },
            "a.md": {0: [self.place.edit("a.md", "초안", "수정")]},
            "old.md": {
                0: [self.place.edit("old.md", "원래", "바뀐")],
                1: [self.place.write("b.md", "초안")],
            },
        }
        calls = steps[task].get(step)
        return _calls(*calls) if calls else DONE


async def test_subagents_side_by_side_keep_what_each_other_wrote(
    conversation: Conversation,
) -> None:
    """One edits the run's file while the other waits, then another worker takes over."""
    conversation.put("old.md", "원래")
    model = _SideBySide(responses=[], offered=[], place=conversation)
    asked = await conversation.run("wait", [], model=model)
    assert asked == ["edit_file"] and conversation.text("a.md") == "수정"
    await conversation.build("resumed", [], model=model)

    assert await conversation.resume(APPROVE) == []

    assert conversation.text("old.md") == "바뀐" and conversation.text("a.md") == "최종"
