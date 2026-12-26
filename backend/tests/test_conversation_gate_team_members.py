"""A team member of a protected chat passes the agent's own privacy checks.

The company checks its web chats and keeps no original text. A team member runs its own model,
its own tools and its own approvals, and saves them below the ``task`` call that started it.
"""

from __future__ import annotations

import itertools
import uuid
from dataclasses import replace
from typing import Any, Literal
from unittest.mock import Mock

import pytest
from deepagents.backends import StateBackend
from deepagents.middleware.subagents import create_sub_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.base import Checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.delegated_child_control import ChildInstructionState
from app.agent_runtime.middleware_registry import build_middleware_instances
from app.agent_runtime.prepared_run_compile import compile_children
from app.agent_runtime.prepared_subagent_catalog import build_prepared_child_catalog
from app.agent_runtime.prepared_task_tool_handler import PreparedStateProjector
from app.agent_runtime.runtime_agent_builder import build_agent
from app.approvals import recording, service
from app.approvals.asked_calls import asked_cards_scope, load_asked_cards
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.child_state import checked_child_receipt
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.guardrails.middleware import Guard, GuardrailMiddleware
from app.guardrails.rules import Rule, RuleSet
from app.models import ApprovalGrant, Conversation, ConversationRun
from app.schemas.conversation_graph_input import CHILD_RECEIPTS_CHANNEL
from app.services import conversation_run_service as runs
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.test_guardrail_middleware import RecordingModel

SECRET = "owner@example.invalid"
MASKED = "[이메일]"
THREAD = "15f7a82c-2dea-4c37-8d1f-9e00129f8351"
LOOKUP = {"id": "lookup-1", "name": "lookup", "args": {"topic": f"연락처 {SECRET}"}}


def said(text: str, *tool_calls: dict[str, Any]) -> AIMessage:
    return AIMessage(text, tool_calls=list(tool_calls), id=str(new_model_call_id()))


class SharedModel(RecordingModel):
    """One model that an agent and its helper share takes the replies in turn."""

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.responses.pop(0))])


class ReadsInstructions(AgentMiddleware):
    state_schema = ChildInstructionState


class Team:
    """An agent, its team member and the storage under the protected checkpointer."""

    def __init__(self, *, action: Literal["redact", "block"] = "redact") -> None:
        self.store = InMemorySaver()
        self.policy = GatePolicy(
            tenant_id=uuid.uuid4(),
            mode="enforce",
            prohibit_original=True,
            surface="web_chat",
            action=action,
        )
        self.ran: list[str] = []
        self.models: list[SharedModel] = []
        self.run: ConversationRun | None = None

    def build(
        self,
        *,
        lead: list[BaseMessage],
        member: list[BaseMessage] | None = None,
        helper: SharedModel | None = None,
        tools: Any = (),
        middleware: Any = (),
    ) -> tuple[Any, Any]:
        """One run's graph: a resume builds another from nothing."""

        @tool
        def lookup(topic: str) -> str:
            """Look up."""
            self.ran.append(topic)
            return f"담당자는 {SECRET} 입니다"

        run_id = str(self.run.id if self.run else uuid.uuid4())
        thread_id = str(self.run.conversation_id) if self.run else THREAD
        self.saver = ProtectedCheckpointSaver(
            self.store, self.policy, thread_id=thread_id, run_id=run_id
        )
        root, helper = SharedModel(responses=lead), helper or SharedModel(responses=member or [])
        self.models += [root, helper]
        spec = {
            "name": "helper",
            "description": "Looks things up",
            "system_prompt": "help",
            "model": helper,
            "tools": [lookup],
            "interrupt_on": {"lookup": True},
            "middleware": [ReadsInstructions()],
        }
        with chat_model_build(self.policy):
            graph = build_agent(
                root,
                [*tools],
                "Be brief.",
                checkpointer=self.saver,
                subagents=[spec],
                middleware=[*middleware],
            )
        self.saver.bind_graph(graph)
        ids = {"thread_id": thread_id, "moldy_run_id": run_id}
        return graph, {"configurable": {**ids, "moldy_tenant_id": str(self.policy.tenant_id)}}

    async def ask(self, **place: str) -> Any:
        task = {"description": f"{SECRET} 담당 업무 확인", "subagent_type": "helper"}
        call = {"id": "task-1", "name": "task", "args": task}
        graph, config = self.build(lead=[said("", call)], member=[said("", LOOKUP)])
        config["configurable"].update(place)
        question = HumanMessage("확인해 주세요", id=str(new_model_call_id()))
        return await graph.ainvoke({"messages": [question]}, config, durability="sync")

    def saved(self) -> dict[str, str]:
        """What each namespace keeps, decoded."""
        found: dict[str, str] = {}
        for (_thread, namespace, _channel, _version), blob in self.store.blobs.items():
            if blob[0] == "empty":
                continue
            found[namespace] = found.get(namespace, "") + repr(self.store.serde.loads_typed(blob))
        for (_thread, namespace, _checkpoint), writes in self.store.writes.items():
            text = repr([self.store.serde.loads_typed(write[2]) for write in writes.values()])
            found[namespace] = found.get(namespace, "") + text
        for namespaces in self.store.storage.values():
            for namespace, rows in namespaces.items():
                text = repr([self.store.serde.loads_typed(row[0]) for row in rows.values()])
                found[namespace] = found.get(namespace, "") + text
        return found


class ApprovalTeam(Team):
    """A protected graph with a persisted chat, a fresh run per turn and a real approval."""

    def __init__(self, db: AsyncSession, conversation: Conversation) -> None:
        super().__init__()
        self.db = db
        self.conversation = conversation
        self.context = unit_context(conversation.user_id)
        self.policy = replace(self.policy, tenant_id=self.context.tenant_id)

    async def start(self, parent: ConversationRun | None = None) -> ConversationRun:
        agent_id = self.conversation.agent_id
        assert agent_id is not None
        run = await runs.create_run(
            self.db,
            conversation_id=self.conversation.id,
            agent_id=agent_id,
            context=self.context,
            source="resume" if parent else "chat",
            input_preview=None,
            parent_run_id=parent.id if parent else None,
            interrupt_id=parent.interrupt_id if parent else None,
        )
        run.run_source = "CHAT"
        await runs.transition_run(self.db, run, "running")
        if parent is None:
            await self.db.commit()
        self.run = run
        return run

    async def ask(self, **place: str) -> Any:
        await self.start()
        return await super().ask(**place)

    async def answer(self, asked: Any, decision: dict[str, Any]) -> Any:
        [waiting] = asked["__interrupt__"]
        parent = self.run
        assert parent is not None
        await runs.transition_run(self.db, parent, "interrupted", interrupt_id=waiting.id)
        [request] = await service.record_pending(
            self.db,
            parent,
            [service.PendingInterrupt(waiting.id, waiting.value)],
            origin=service.RunOrigin("Team"),
        )
        await self.db.commit()
        cards = await load_asked_cards(self.db, str(self.conversation.id), self.context)
        [card] = cards
        [action] = waiting.value["action_requests"]
        assert not card.root and card.calls == ((action["name"], action["args"]),)
        assert SECRET not in repr(request.actions)
        resumed = await self.start(parent)
        responses = {waiting.id: {"decisions": [decision]}}
        await recording.claim_resume(
            self.db,
            parent_run_id=parent.id,
            actor_id=parent.user_id,
            responses=responses,
            resumed_run_id=resumed.id,
        )
        await self.db.commit()
        with asked_cards_scope(cards):
            graph, config = self.build(lead=[said("끝")], member=[said(f"{SECRET} 확인")])
            result = await graph.ainvoke(Command(resume=responses), config, durability="sync")
        grant = await self.db.scalar(
            select(ApprovalGrant).where(ApprovalGrant.approval_request_id == request.id)
        )
        assert grant is not None
        [tool_result] = [m for m in self.models[-1].seen[-1] if isinstance(m, ToolMessage)]
        assert tool_result.tool_call_id == grant.tool_call_id == action["tool_call_id"]
        assert grant.args_digest == service.digest(action["args"])
        if decision["type"] == "approve":
            assert grant.status == "consumed" and grant.consumed_run_id == resumed.id
        else:
            assert grant.status == "rejected" and grant.consumed_run_id is None
        await runs.transition_run(self.db, resumed, "completed")
        await self.db.commit()
        return result


@pytest.fixture
async def approval_team(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> ApprovalTeam:
    team = ApprovalTeam(db, await seed_conversation(db))
    monkeypatch.setattr("app.agent_runtime.checkpointer._checkpointer", team.store)
    return team


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_the_original_reaches_neither_the_model_nor_the_storage(
    approval_team: ApprovalTeam, decision: str
) -> None:
    team = approval_team
    asked = await team.ask()
    [waiting] = asked["__interrupt__"]
    [action] = waiting.value["action_requests"]
    assert action["name"] == "lookup"
    assert action["args"] == {"topic": f"연락처 {MASKED}"}
    assert team.ran == []

    note = {"message": f"{SECRET} 말고 다른 분"} if decision == "reject" else {}
    done = await team.answer(asked, {"type": decision, **note})

    assert "__interrupt__" not in done
    assert team.ran == ([f"연락처 {MASKED}"] if decision == "approve" else [])
    [result] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert result.content == f"{MASKED} 확인"
    assert done["messages"][-1].content == "끝"

    seen = repr([model.seen for model in team.models])
    assert MASKED in seen and SECRET not in seen
    saved = team.saved()
    assert {name.partition(":")[0] for name in saved} == {"", "tools"}
    for namespace, text in saved.items():
        assert SECRET not in text, namespace
        assert MASKED in text, namespace


async def test_the_helper_that_every_agent_has_passes_the_same_checks() -> None:
    @tool
    def lookup(topic: str) -> str:
        """Look up."""
        return f"담당자는 {SECRET} 입니다"

    team = Team()
    task = {"description": "담당자 확인", "subagent_type": "general-purpose"}
    call = {"id": "task-1", "name": "task", "args": task}
    graph, config = team.build(
        lead=[said("", call), said("", LOOKUP), said("확인"), said("끝")], tools=[lookup]
    )
    question = HumanMessage("확인해 주세요", id=str(new_model_call_id()))

    done = await graph.ainvoke({"messages": [question]}, config, durability="sync")

    assert done["messages"][-1].content == "끝"
    seen = repr(team.models[0].seen)
    assert f"담당자는 {MASKED} 입니다" in seen and SECRET not in seen
    assert SECRET not in repr(team.saved())


class FailsOnce(SharedModel):
    """The provider refuses the first request."""

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        if not self.seen:
            self.seen.append(list(messages))
            raise ConnectionError("try again")
        return super()._generate(messages, *args, **kwargs)


async def test_a_retried_delegation_runs_the_team_member_again() -> None:
    """LangGraph numbers the namespace of the second graph that one step runs."""
    team = Team()
    retry = build_middleware_instances(
        [{"type": "tool_retry", "params": {"max_retries": 1, "initial_delay": 0}}]
    )
    task = {"description": f"{SECRET} 담당 업무 확인", "subagent_type": "helper"}
    lead: list[BaseMessage] = [said("", {"id": "task-1", "name": "task", "args": task}), said("끝")]
    graph, config = team.build(
        lead=lead, helper=FailsOnce(responses=[said(f"{SECRET} 확인")]), middleware=retry
    )
    question = HumanMessage("확인해 주세요", id=str(new_model_call_id()))

    done = await graph.ainvoke({"messages": [question]}, config, durability="sync")

    [result] = [m for m in done["messages"] if isinstance(m, ToolMessage)]
    assert result.content == f"{MASKED} 확인"
    saved = team.saved()
    assert any(name.endswith("|1") for name in saved) and SECRET not in repr(saved)


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_team_member_asks_after_an_earlier_message_is_edited(
    approval_team: ApprovalTeam, decision: str
) -> None:
    """LangGraph looks for what the member had saved before the message that was edited."""
    team = approval_team
    greeting_run = await team.start()
    greeting = HumanMessage("안녕하세요", id=str(new_model_call_id()))
    graph, config = team.build(lead=[said("반갑습니다")])
    await graph.ainvoke({"messages": [greeting]}, config, durability="sync")
    edited_from = (await graph.aget_state(config)).config["configurable"]["checkpoint_id"]
    await runs.transition_run(team.db, greeting_run, "completed")
    await team.db.commit()
    await team.answer(await team.ask(), {"type": "approve"})
    assert team.ran == [f"연락처 {MASKED}"]
    team.ran.clear()

    asked = await team.ask(checkpoint_id=edited_from)
    done = await team.answer(asked, {"type": decision})

    assert done["messages"][-1].content == "끝"
    assert team.ran == ([f"연락처 {MASKED}"] if decision == "approve" else [])
    assert SECRET not in repr(team.saved())


@pytest.mark.parametrize(
    "before",
    [
        {"checkpoint_id": SECRET},
        {"checkpoint_id": "1f2003e4-1654-6546-8006-2eb47abeb1ca", "thread_id": str(uuid.uuid4())},
        {"checkpoint_id": "1f2003e4-1654-6546-8006-2eb47abeb1ca", "checkpoint_ns": SECRET},
    ],
    ids=["not an id", "another chat", "another place"],
)
async def test_only_a_checkpoint_of_this_chat_bounds_what_is_listed(before: dict[str, str]) -> None:
    team = Team()
    await team.ask()
    config: RunnableConfig = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
    with pytest.raises(GateRejected):
        [_ async for _ in team.saver.alist(config, before={"configurable": before})]


async def test_a_blocking_company_stops_the_team_member_before_its_model() -> None:
    team = Team(action="block")
    with pytest.raises(GateRejected):
        await team.ask()
    assert team.ran == [] and SECRET not in repr(team.saved())


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_message_ids_that_look_like_numbers_do_not_stop_the_team_member(
    monkeypatch: pytest.MonkeyPatch, approval_team: ApprovalTeam, decision: str
) -> None:
    """LangGraph and Deep Agents number the messages of a team member themselves."""
    team = approval_team
    numbers = itertools.count()
    monkeypatch.setattr(
        uuid, "uuid4", lambda: uuid.UUID(f"16614578-56fa-4{next(numbers):03x}-bfb0-7c162070e83f")
    )
    asked = await team.ask()
    done = await team.answer(asked, {"type": decision})
    assert team.ran == ([f"연락처 {MASKED}"] if decision == "approve" else [])
    assert done["messages"][-1].content == "끝"


@pytest.mark.parametrize(
    "namespace",
    [
        "tools:not-a-task",
        "model:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351",
        "tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351|",
        f"tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351|{SECRET}",
        "1",
        "tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351|0",
        "tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351|1|2",
        "tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351|01012345678",
    ],
)
async def test_an_unknown_namespace_is_refused(namespace: str) -> None:
    team = Team()
    await team.ask()
    with pytest.raises(GateRejected):
        await team.saver.aget_tuple(
            {"configurable": {"thread_id": THREAD, "checkpoint_ns": namespace}}
        )


async def test_an_agent_without_a_team_has_no_namespace_of_its_own() -> None:
    team = Team()
    await team.ask()
    [namespace] = [name for name in team.saved() if name]
    alone = ProtectedCheckpointSaver(team.store, team.policy, thread_id=THREAD, run_id=None)
    with pytest.raises(GateRejected):
        await alone.aget_tuple({"configurable": {"thread_id": THREAD, "checkpoint_ns": namespace}})


def _copied(checkpoint: Checkpoint) -> Checkpoint:
    return {**checkpoint, "id": str(new_model_call_id())}


async def test_an_unknown_step_of_a_team_member_is_not_read() -> None:
    team = Team()
    await team.ask()
    [namespace] = [name for name in team.saved() if name]
    config: RunnableConfig = {"configurable": {"thread_id": THREAD, "checkpoint_ns": namespace}}
    saved = await team.store.aget_tuple(config)
    assert saved is not None and await team.saver.aget_tuple(config)
    known = await team.store.aput(config, _copied(saved.checkpoint), saved.metadata, {})
    assert await team.saver.aget_tuple(known)
    saved.checkpoint["versions_seen"]["Unknown.step"] = {}
    unknown = await team.store.aput(config, _copied(saved.checkpoint), saved.metadata, {})
    with pytest.raises(GateRejected):
        await team.saver.aget_tuple(unknown)


_CHILD_ID = "8e0c1f6a-2dea-4c37-8d1f-9e00129f8351"


@pytest.mark.parametrize(
    "change",
    [
        {"run": _CHILD_ID},
        {"child": SECRET},
        {"tool": SECRET},
        {"outputs": {SECRET: []}},
        {"outputs": {"reply-1": [SECRET]}},
        {"note": SECRET},
    ],
    ids=["other run", "child", "call", "reply", "instruction", "extra field"],
)
async def test_only_server_ids_prove_that_an_instruction_was_read(change: dict[str, Any]) -> None:
    policy, run_id = Team().policy, str(uuid.uuid4())
    proof = {
        "child": _CHILD_ID,
        "run": run_id,
        "tool": "task-1",
        "outputs": {"reply-1": [_CHILD_ID]},
    }
    assert await checked_child_receipt(policy, proof, run_id) == proof
    with pytest.raises(GateRejected):
        await checked_child_receipt(policy, {**proof, **change}, run_id)


async def test_the_storage_of_a_team_member_checks_that_proof() -> None:
    team = Team()
    await team.ask()
    [namespace] = [name for name in team.saved() if name]
    config: RunnableConfig = {"configurable": {"thread_id": THREAD, "checkpoint_ns": namespace}}
    saved = await team.saver.aget_tuple(config)
    assert saved is not None
    proof = {"child": _CHILD_ID, "run": team.saver.run_id, "tool": "task-1", "outputs": {}}

    async def save(value: dict[str, Any]) -> None:
        writes = [(CHILD_RECEIPTS_CHANNEL, value)]
        await team.saver.aput_writes(saved.config, writes, str(uuid.uuid4()))

    await save(proof)
    assert _CHILD_ID in team.saved()[namespace]
    with pytest.raises(GateRejected):
        await save({**proof, "child": SECRET})
    assert SECRET not in repr(team.saved())


def test_a_member_built_ahead_of_the_run_keeps_no_way_back_to_the_original() -> None:
    model = SharedModel(responses=[])
    catalog = build_prepared_child_catalog(
        [], model=model, tools=[], permissions=None, stored_policy={}
    )
    pseudonyms = Rule("people", ("kr_model",), frozenset(["llm_send"]), "pseudonymize")
    policy = Team().policy
    found: list[Guard] = []

    def compile_child(spec: Any, **_: Any) -> Any:
        found.extend(m.guard for m in spec["middleware"] if isinstance(m, GuardrailMiddleware))
        return create_sub_agent(spec)

    compile_children(
        catalog,
        guards=None,
        compile_child=compile_child,
        parent_middleware=[],
        backend=StateBackend(),
        projector=PreparedStateProjector(),
        admission_factory=Mock(),
        skills=None,
        interrupt_on=None,
        guard=Guard(RuleSet("test", 1, (pseudonyms,)), policy.tenant_id),
        conversation_gate=policy,
    )

    assert found
    for guard in found:
        assert [rule.action for rule in guard.rules.rules] == ["redact"]
