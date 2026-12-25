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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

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
from app.approvals.file_changes import FileChangeGate, with_saved_asks
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.guardrails.tool_risk import ToolPolicy, policy_from_actions
from tests.authz.unit_scope_fixture import unit_context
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
    thread: str = field(default_factory=lambda: str(uuid.uuid4()))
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
            agent_id=str(uuid.uuid4()),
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
        self.graph, _, self.config = await builder._prepare_agent(
            self.cfg(mode, **settings),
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

    async def settle(self, decision: Mapping[str, Any], waiting: list[str]) -> list[str]:
        """Answers until the run stops asking for ``waiting``: a scheduled run resumed as a
        chat asks once more on its own approval step."""
        asked = await self.resume(decision)
        return await self.resume(decision) if asked == waiting else asked

    async def _go(self, given: Any) -> list[str]:
        await self.graph.ainvoke(given, self.config, durability="sync")
        return await self.asked()

    async def asked(self) -> list[str]:
        """What the run now waits for a person to decide."""
        state = await self.graph.aget_state(self.config, subgraphs=True)
        waiting = [i.value for task in state.tasks for i in task.interrupts]
        return [action["name"] for value in waiting for action in value["action_requests"]]

    async def results(self) -> list[ToolMessage]:
        state = await self.graph.aget_state(self.config)
        return [m for m in state.values["messages"] if isinstance(m, ToolMessage)]


@pytest.fixture
def conversation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Conversation:
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.checkpointer._checkpointer", MemorySaver())
    return Conversation(monkeypatch, tmp_path)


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

    assert await conversation.settle(APPROVE, ["edit_file"]) == []

    assert conversation.text("old.md") == "하나 둘"
    assert conversation.text("second.md") == "둘째"
    assert conversation.text("new.md") == "수정본"


@pytest.mark.parametrize("mode", ["wait", "resumed"])
async def test_a_rejection_holds_although_the_file_is_gone_by_then(
    conversation: Conversation, mode: str
) -> None:
    conversation.put("report.md", "원래")
    write = _calls(conversation.write("report.md", "바뀐"))
    assert await conversation.run("wait", [write]) == ["write_file"]
    (conversation.folder / "report.md").unlink()
    await conversation.build(mode, [DONE])

    assert await conversation.settle(REJECT, ["write_file"]) == []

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

    assert await conversation.settle(REJECT, ["write_file"]) == []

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
@pytest.mark.parametrize("mode", ["wait", "block"])
@pytest.mark.parametrize("setting", ALWAYS)
async def test_an_approval_set_for_the_tool_holds_for_new_files(
    conversation: Conversation, setting: str, mode: str, who: str
) -> None:
    write = _calls(conversation.write("new.md", "주민번호 900101-1234568"))

    asked = await conversation.run(mode, _by(who, write), **ALWAYS[setting])

    assert asked == (["write_file"] if mode == "wait" else [])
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
    assert await conversation.settle(APPROVE, asked) == []
    assert conversation.text(f"{NAME}.md") == "바뀐 내용"
    assert conversation.text(f"{NAME}-새 파일.md") == "초안"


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

    assert await conversation.settle(APPROVE, asked) == []

    assert conversation.text("old.md") == "바뀐" and conversation.text("a.md") == "최종"
