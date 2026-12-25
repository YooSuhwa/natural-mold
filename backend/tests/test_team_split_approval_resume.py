"""One tool call is approved once when the first run was split with team members.

The first turn of an agent with team members runs on the prepared graph; the answer to its
approval always runs on the ordinary graph. Both must wait for the person on the same graph
node, or the answer is dropped and the same call is asked again.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.types import Command
from pydantic import Field
from sqlalchemy import select

from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime import subagents
from app.agent_runtime.runtime import connection_guard
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery import identity
from app.chat_recovery.fence import (
    APPROVAL_STEP_KEY,
    RunFence,
    claim_run_owner,
    fence_for_run,
    run_fence_scope,
)
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    PinnedGuardrails,
    pin_run_guardrails,
)
from app.guardrails.policy import CompanyPolicy, policy_to_settings
from app.models.conversation_child_task import (
    ConversationChildInstruction,
    ConversationChildTask,
)
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import conversation_stream_service
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    admit_chat_execution,
)
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_service import transition_run
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.f07_support import FakeToolModel
from tests.conftest import TestSession
from tests.feature_setting_helpers import enable_child_instructions
from tests.test_team_split import prepare_team

CLOCK = {"id": "clock-1", "name": "current_datetime", "args": {}}
QUESTION = {"id": "ask-1", "name": "ask_user", "args": {"question": "어느 도시인가요?"}}


class WorkerStopped(Exception):
    """The worker process ended while the model was being called."""


def said(text: str, *tool_calls: dict[str, Any]) -> AIMessage:
    """A model reply whose ID the privacy check never takes for a phone number."""
    return AIMessage(text, tool_calls=list(tool_calls), id=str(new_model_call_id()))


class TurnModel(FakeToolModel):
    """The agent and its team member take the next reply, also from a copy of the model."""

    replies: Any
    seen: Any = Field(default_factory=list)

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append(messages)
        reply = self.replies.popleft()
        if isinstance(reply, WorkerStopped):
            raise reply
        return ChatResult(generations=[ChatGeneration(message=reply)])


@dataclass
class Turn:
    """One run and what its graph returned when it stopped."""

    run_id: uuid.UUID
    result: Any

    @property
    def asked(self) -> list[str]:
        return [
            action["name"]
            for item in self.result.get("__interrupt__", ())
            for action in item.value["action_requests"]
        ]

    @property
    def outputs(self) -> list[str]:
        return [str(m.content) for m in self.result["messages"] if isinstance(m, ToolMessage)]

    @property
    def answers(self) -> dict[str, str]:
        found = [m for m in self.result["messages"] if isinstance(m, ToolMessage)]
        assert len({m.tool_call_id for m in found}) == len(found)
        return {m.tool_call_id: str(m.content) for m in found}


class Split:
    """The split first run of one conversation and the ordinary runs that answer it."""

    def __init__(self, db: Any, monkeypatch: pytest.MonkeyPatch, seed: Any, prepare: Any) -> None:
        self.db, self.monkeypatch, self.seed, self.prepare = db, monkeypatch, seed, prepare
        self.resumed: Any = None
        self.model: Any = None
        self.member_read: list[Any] = []
        self.gate: GatePolicy | None = None

    async def protect(self) -> None:
        """The company checks its web chats and keeps no original text."""
        tenant_id = self.seed.graph.context.tenant_id
        tenant = await self.db.get_one(Tenant, tenant_id, populate_existing=True)
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: ConversationGateConfig(
                web_mode="enforce", prohibit_original=True
            ).model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
        await self.db.commit()
        self.gate = await current_web_ingress_policy(self.db, tenant_id)
        assert self.gate.mode == "enforce"

    async def pin(self, db: Any, run: ConversationRun, *, resume: bool) -> PinnedGuardrails:
        """The policies of one run, as the worker pins them before the graph is built."""
        if self.gate is not None:
            run.metadata_json = {
                **(run.metadata_json or {}),
                ADMISSION_METADATA_KEY: self.gate.to_snapshot(),
            }
            await db.commit()
        return await pin_run_guardrails(
            db,
            run_id=run.id,
            conversation_id=run.conversation_id,
            context=self.seed.graph.context,
            agent_id=run.agent_id,
            runtime_profile="standard",
            resume=resume,
            admission_policy=self.gate,
        )

    async def first(
        self,
        *tool_calls: dict[str, Any],
        history: Sequence[Any] = (),
        member: Sequence[AIMessage] = (),
    ) -> Turn:
        run = await self.db.get_one(ConversationRun, self.seed.run_id, populate_existing=True)
        await self.pin(self.db, run, resume=False)
        reply = said("" if tool_calls else "done", *tool_calls)
        kit.SENDS.clear()
        send = kit.GuardedScriptedModel._generate

        def generate(model: Any, messages: Any, *args: Any, **kwargs: Any) -> Any:
            if model._tag == self.seed.child_model:
                self.member_read.append(messages)
            return send(model, messages, *args, **kwargs)

        self.monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", generate)
        lease, _ = await adapter.materialize(
            self.seed,
            self.prepare,
            {
                self.seed.root_model: [reply],
                self.seed.child_model: list(member) or [AIMessage("unused")],
            },
        )
        assert any(i.endswith(":start_team_task") for i in lease.descriptor_ids)
        run = await self.db.get_one(ConversationRun, self.seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(self.prepare.execution_cfg)
        await self.db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            asked = [
                message.model_copy(update={"id": message.id or str(new_model_call_id())})
                for message in lease.messages
            ]
            result = await lease.runnable.ainvoke(
                {"messages": [*history, *asked]}, dict(lease.config), durability="sync"
            )
        return Turn(run.id, result)

    async def forget_layout(self) -> None:
        """The run as the release before this one left it."""
        run = await self.db.get_one(ConversationRun, self.seed.run_id, populate_existing=True)
        run.metadata_json = {
            key: value for key, value in run.metadata_json.items() if key != APPROVAL_STEP_KEY
        }
        await self.db.commit()

    async def answer(
        self, asked_by: Turn, decisions: list[dict[str, Any]], *replies: AIMessage | WorkerStopped
    ) -> Turn:
        """A worker claims the resume run and rebuilds the graph from nothing."""
        ctx = self.seed.graph.context
        async with TestSession() as db:
            [waiting] = asked_by.result["__interrupt__"]
            parent = await db.get_one(ConversationRun, asked_by.run_id)
            await transition_run(db, parent, "interrupted", interrupt_id=waiting.id)
            await db.commit()
            accepted = await admit_chat_execution(
                db,
                OwnedExecutionRequest(
                    parent.conversation_id,
                    self.seed.graph.agent_id,
                    ctx,
                    "chat",
                    None,
                    run_source="resume",
                    parent_run_id=parent.id,
                    interrupt_id=waiting.id,
                    run_metadata={"skill_policy_mode": "enforce"},
                    allow_legacy_resume=True,
                ),
            )
            self.script(replies)
            cfg, fence = await self.claim(db, accepted.run_id, resume=True)
        self.resumed = fence.run_id
        answer = Command(resume={waiting.id: {"decisions": decisions}})
        return Turn(fence.run_id, await self.run(cfg, fence, answer))

    async def say(self, after: Turn, *, prepared: bool) -> Turn:
        """The next message of the chat, on the prepared or the ordinary graph."""
        async with TestSession() as db:
            previous = await db.get_one(ConversationRun, after.run_id)
            await transition_run(db, previous, "completed")
            await db.commit()
            accepted = await admit_chat_execution(
                db,
                OwnedExecutionRequest(
                    previous.conversation_id,
                    self.seed.graph.agent_id,
                    self.seed.graph.context,
                    "chat",
                    None,
                    run_metadata={"skill_policy_mode": "enforce"},
                ),
            )
            if prepared:
                await db.commit()
                self.seed = replace(
                    self.seed,
                    run_id=accepted.run_id,
                    request=replace(self.seed.request, run_id=accepted.run_id),
                )
                return await self.first()
            self.script(())
            cfg, fence = await self.claim(db, accepted.run_id, resume=False)
        graph_input = {"messages": [HumanMessage("고마워요.", id=str(new_model_call_id()))]}
        return Turn(fence.run_id, await self.run(cfg, fence, graph_input))

    async def claim(self, db: Any, run_id: uuid.UUID, *, resume: bool) -> tuple[Any, RunFence]:
        run = await db.get_one(ConversationRun, run_id)
        run.status = "running"
        claim_run_owner(run, f"worker-{uuid.uuid4()}")
        await db.commit()
        ctx = self.seed.graph.context
        cfg = await resolve_agent_context(
            db, run.conversation_id, self.seed.user, context=ctx, contract_chat=True
        )
        cfg.run_path = "chat"
        pinned = await self.pin(db, run, resume=resume)
        cfg.guardrail_rules, cfg.tool_risk = pinned.rules, pinned.tool_risk
        cfg.conversation_gate = pinned.conversation_gate
        cfg.guardrail_resolved = True
        fence = fence_for_run(run).with_config(cfg)
        await db.commit()
        return cfg, fence

    async def recover(self, *replies: AIMessage) -> Turn:
        """Another worker takes over the resume run that is still marked as running."""
        self.script(replies)
        async with TestSession() as db:
            cfg, fence = await self.claim(db, self.resumed, resume=True)
        return Turn(self.resumed, await self.run(cfg, fence, None))

    def script(self, replies: Sequence[Any]) -> None:
        """What the agent and its team member answer, in the order in which they are asked."""
        self.model = TurnModel(responses=[], replies=deque(replies or [said("done")]))
        self.monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [self.model])

    async def run(self, cfg: Any, fence: Any, graph_input: Any) -> Any:
        with run_fence_scope(fence):
            graph, _, config = await builder._prepare_agent(
                cfg, messages_history=[], run_id=str(fence.run_id)
            )
            return await graph.ainvoke(graph_input, config, durability="sync")


async def _model_key(*_args: Any, **_kwargs: Any) -> str:
    return "sk-test"


@pytest.fixture(params=[True, False], ids=["guarded", "unguarded"])
async def split(
    request: pytest.FixtureRequest,
    concurrent_sqlite_sessions: Any,
    db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(builder, "_DATA_DIR", tmp_path)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.async_session", TestSession)
    monkeypatch.setattr(connection_guard, "guard_wanted", lambda *_args, **_kwargs: request.param)
    monkeypatch.setattr(conversation_stream_service, "resolve_llm_api_key_for_agent", _model_key)
    monkeypatch.setattr(subagents, "resolve_llm_api_key_for_agent", _model_key)
    monkeypatch.setattr(identity, "child_runtime_pin", lambda *_args: "pinned")
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    tenant = await db.get_one(Tenant, seed.graph.context.tenant_id)
    tenant.settings = {
        **(tenant.settings or {}),
        "guardrails": policy_to_settings(
            CompanyPolicy("open", always_ask_tools=frozenset({"current_datetime"}))
        ),
    }
    await db.commit()
    yield Split(db, monkeypatch, seed, prepare)
    await registry.terminalize(seed.run_id)


async def test_an_approved_call_runs_without_a_second_question(split: Split) -> None:
    first = await split.first(CLOCK)
    assert first.asked == ["current_datetime"]

    done = await split.answer(first, [{"type": "approve"}])

    assert done.asked == []
    assert "now_iso" in done.answers["clock-1"]
    assert done.result["messages"][-1].content == "done"


async def test_a_rejected_call_never_runs_and_is_not_asked_again(split: Split) -> None:
    first = await split.first(CLOCK)

    done = await split.answer(first, [{"type": "reject", "message": "지금은 필요 없습니다"}])

    assert done.asked == []
    assert "지금은 필요 없습니다" in done.answers["clock-1"]
    assert "now_iso" not in done.answers["clock-1"]


async def test_another_call_after_the_approved_one_is_asked_on_its_own(split: Split) -> None:
    first = await split.first(CLOCK)
    again = {**CLOCK, "id": "clock-2"}

    second = await split.answer(first, [{"type": "approve"}], said("", again))
    assert second.asked == ["current_datetime"]
    assert set(second.answers) == {"clock-1"}

    done = await split.answer(second, [{"type": "approve"}])
    assert done.asked == []
    assert set(done.answers) == {"clock-1", "clock-2"}


async def test_a_later_call_is_asked_even_when_the_model_repeats_the_call_id(split: Split) -> None:
    """Some models number their calls again from the start in every message."""
    first = await split.first(CLOCK)

    second = await split.answer(first, [{"type": "approve"}], said("", CLOCK))
    assert second.asked == ["current_datetime"]
    assert len(second.outputs) == 1

    done = await split.answer(second, [{"type": "reject", "message": "이번에는 안 됩니다"}])
    assert done.asked == []
    assert ["now_iso" in output for output in done.outputs] == [True, False]


async def test_an_earlier_turn_with_the_same_call_id_does_not_answer_this_one(split: Split) -> None:
    earlier = [
        HumanMessage("몇 시인가요?"),
        AIMessage("", tool_calls=[CLOCK]),
        ToolMessage("earlier turn", tool_call_id="clock-1"),
        AIMessage("9시입니다."),
    ]

    first = await split.first(CLOCK, history=earlier)

    assert first.asked == ["current_datetime"]
    assert first.outputs == ["earlier turn"]


async def test_a_question_and_an_approval_asked_together_are_answered_together(
    split: Split,
) -> None:
    first = await split.first(QUESTION, CLOCK)
    assert first.asked == ["ask_user", "current_datetime"]

    done = await split.answer(first, [{"type": "respond", "message": "서울"}, {"type": "approve"}])

    assert done.asked == []
    assert done.answers["ask-1"] == "서울"
    assert "now_iso" in done.answers["clock-1"]


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_another_worker_finishes_an_answered_call_without_asking_again(
    split: Split, decision: str
) -> None:
    """The worker stops after the answer was used, before the model was called again."""
    first = await split.first(CLOCK)
    with pytest.raises(WorkerStopped):
        await split.answer(first, [{"type": decision}], WorkerStopped())

    done = await split.recover()

    assert done.asked == []
    assert ("now_iso" in done.answers["clock-1"]) is (decision == "approve")
    assert done.result["messages"][-1].content == "done"


@pytest.mark.parametrize("protected", [False, True])
async def test_a_run_that_was_already_waiting_still_finishes(
    split: Split, monkeypatch: pytest.MonkeyPatch, protected: bool
) -> None:
    """The release before this one left the approval on the node its own graph used."""
    if protected:
        await split.protect()
    from app.agent_runtime import prepared_run_materializer

    compile_root = prepared_run_materializer.compile_root
    monkeypatch.setattr(
        prepared_run_materializer,
        "compile_root",
        lambda **kwargs: compile_root(**{**kwargs, "approval_step": False}),
    )
    turn = await split.first(CLOCK)
    await split.forget_layout()

    turn = await split.answer(turn, [{"type": "approve"}])
    if turn.asked:
        assert "clock-1" not in turn.answers
        turn = await split.answer(turn, [{"type": "approve"}])

    assert turn.asked == []
    assert "now_iso" in turn.answers["clock-1"]


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_protected_chat_finishes_after_the_answer(split: Split, decision: str) -> None:
    """The privacy check reads the prepared graph's checkpoint for the ordinary graph."""
    await split.protect()
    first = await split.first(CLOCK)
    assert first.asked == ["current_datetime"]

    done = await split.answer(first, [{"type": decision}])

    assert done.asked == []
    assert ("now_iso" in done.answers["clock-1"]) is (decision == "approve")
    assert done.result["messages"][-1].content == "done"


async def test_a_protected_chat_asks_again_about_another_call(split: Split) -> None:
    await split.protect()
    first = await split.first(CLOCK)
    again = {**CLOCK, "id": "clock-2"}

    second = await split.answer(first, [{"type": "approve"}], said("", again))
    assert second.asked == ["current_datetime"]
    assert set(second.answers) == {"clock-1"}

    done = await split.answer(second, [{"type": "reject"}])
    assert done.asked == []
    assert "now_iso" not in done.answers["clock-2"]


async def test_another_worker_finishes_an_answer_in_a_protected_chat(split: Split) -> None:
    await split.protect()
    first = await split.first(CLOCK)
    with pytest.raises(WorkerStopped):
        await split.answer(first, [{"type": "approve"}], WorkerStopped())

    done = await split.recover()

    assert done.asked == []
    assert "now_iso" in done.answers["clock-1"]


@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("asks", [True, False])
async def test_a_protected_chat_takes_the_next_message(
    split: Split, asks: bool, prepared: bool
) -> None:
    await split.protect()
    turn = await split.first(*([CLOCK] if asks else []))
    if asks:
        turn = await split.answer(turn, [{"type": "approve"}])

    turn = await split.say(turn, prepared=prepared)

    assert turn.asked == []
    assert turn.result["messages"][-1].content == "done"


def delegate(split: Split, call_id: str = "task-1") -> dict[str, Any]:
    args = {"description": "지금 몇 시인지 확인해 주세요", "subagent_type": split.seed.child_name}
    return {"id": call_id, "name": "task", "args": args}


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_team_member_asks_before_its_own_tool_runs(
    split: Split, decision: str, protected: bool
) -> None:
    if protected:
        await split.protect()
    first = await split.first(delegate(split), member=[said("", CLOCK)])
    assert first.asked == ["current_datetime"]

    done = await split.answer(first, [{"type": decision}], said("확인했습니다"), said("done"))

    assert done.asked == []
    assert done.answers == {"task-1": "확인했습니다"}
    assert done.result["messages"][-1].content == "done"
    [result] = [m for m in split.model.seen[0] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == "clock-1"
    assert ("now_iso" in result.text) is (decision == "approve")

    assert (await split.say(done, prepared=True)).result["messages"][-1].content == "done"


@pytest.mark.parametrize("protected", [False, True])
async def test_a_team_member_can_ask_again(split: Split, protected: bool) -> None:
    if protected:
        await split.protect()
    first = await split.first(delegate(split), member=[said("", CLOCK)])

    again = await split.answer(first, [{"type": "reject"}], said("", {**CLOCK, "id": "clock-2"}))
    assert again.asked == ["current_datetime"] and again.answers == {}
    done = await split.answer(again, [{"type": "approve"}], said("확인했습니다"), said("done"))

    assert done.answers == {"task-1": "확인했습니다"}
    results = {m.tool_call_id: m.text for m in split.model.seen[0] if isinstance(m, ToolMessage)}
    assert results.keys() == {"clock-1", "clock-2"}
    assert "now_iso" in results["clock-2"] and "now_iso" not in results["clock-1"]


PRIVATE = "owner@example.invalid"


async def test_the_first_run_of_a_team_checks_what_its_member_reads(split: Split) -> None:
    await split.protect()
    look = {"id": "note-1", "name": "read_file", "args": {"file_path": f"/{PRIVATE}/note.md"}}

    first = await split.first(delegate(split), member=[said("", look), said("", CLOCK)])

    assert first.asked == ["current_datetime"]
    read = repr(split.member_read)
    assert "[이메일]/note.md" in read and PRIVATE not in read


async def test_a_person_can_add_an_instruction_while_a_team_member_waits(
    split: Split, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_child_instructions(monkeypatch, True)
    await split.protect()
    first = await split.first(delegate(split), member=[said("", CLOCK)])
    async with TestSession() as db:
        child_id = await db.scalar(select(ConversationChildTask.id))
        db.add(
            ConversationChildInstruction(
                child_id=child_id,
                client_request_id=str(uuid.uuid4()),
                sequence=1,
                text=f"{PRIVATE} 기준으로 알려 주세요",
            )
        )
        await db.commit()

    done = await split.answer(first, [{"type": "reject"}], said("확인했습니다"), said("done"))

    assert done.answers == {"task-1": "확인했습니다"}
    read = repr(split.model.seen)
    assert "[이메일] 기준으로 알려 주세요" in read and PRIVATE not in read
    async with TestSession() as db:
        assert await db.scalar(select(ConversationChildInstruction.status)) == "applied"
