"""One tool call is approved once when the first run was split with team members.

The first turn of an agent with team members runs on the prepared graph; the answer to its
approval always runs on the ordinary graph. Both must wait for the person on the same graph
node, or the answer is dropped and the same call is asked again.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.agent_runtime import runtime_component_builder as builder
from app.agent_runtime.runtime import connection_guard
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import (
    APPROVAL_STEP_KEY,
    claim_run_owner,
    fence_for_run,
    run_fence_scope,
)
from app.guardrails.policy import CompanyPolicy, policy_to_settings, resolve_tool_risk
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    admit_chat_execution,
)
from app.services.conversation_run_service import transition_run
from app.services.prepared_run_adapter import chat_config_resolver
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz.f07_support import FakeToolModel
from tests.conftest import TestSession
from tests.test_team_split import prepare_team

CLOCK = {"id": "clock-1", "name": "current_datetime", "args": {}}
QUESTION = {"id": "ask-1", "name": "ask_user", "args": {"question": "어느 도시인가요?"}}


class WorkerStopped(Exception):
    """The worker process ended while the model was being called."""


class StoppingModel(FakeToolModel):
    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        raise WorkerStopped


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

    async def first(self, *tool_calls: dict[str, Any], history: Sequence[Any] = ()) -> Turn:
        lease, _ = await adapter.materialize(
            self.seed,
            self.prepare,
            {
                self.seed.root_model: [AIMessage("", tool_calls=list(tool_calls))],
                self.seed.child_model: [AIMessage("unused")],
            },
        )
        assert any(i.endswith(":start_team_task") for i in lease.descriptor_ids)
        run = await self.db.get_one(ConversationRun, self.seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(self.prepare.execution_cfg)
        await self.db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            result = await lease.runnable.ainvoke(
                {"messages": [*history, *lease.messages]}, dict(lease.config), durability="sync"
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
            run = await db.get_one(ConversationRun, accepted.run_id)
            run.status = "running"
            claim_run_owner(run, "worker-b")
            await db.commit()
            cfg = await chat_config_resolver(self.seed.user, ctx)(db, run)
            cfg.tool_risk = await resolve_tool_risk(db, ctx.tenant_id, cfg.runtime_profile)
            cfg.guardrail_resolved = True
            fence = fence_for_run(run).with_config(cfg)
            await db.commit()
        self.resumed = cfg, run.id
        answer = Command(resume={"decisions": decisions})
        return Turn(run.id, await self.run(cfg, fence, answer, replies))

    async def recover(self) -> Turn:
        """Another worker takes over the resume run that is still marked as running."""
        cfg, run_id = self.resumed
        async with TestSession() as db:
            run = await db.get_one(ConversationRun, run_id)
            claim_run_owner(run, "worker-c")
            fence = fence_for_run(run).with_config(cfg)
            await db.commit()
        return Turn(run_id, await self.run(cfg, fence, None, ()))

    async def run(self, cfg: Any, fence: Any, graph_input: Any, replies: Any) -> Any:
        stopping = any(isinstance(reply, WorkerStopped) for reply in replies)
        model = (StoppingModel if stopping else FakeToolModel)(
            responses=[AIMessage("done")] if stopping or not replies else list(replies)
        )
        self.monkeypatch.setattr(builder, "_build_model_candidates", lambda _cfg: [model])
        with run_fence_scope(fence):
            graph, _, config = await builder._prepare_agent(
                cfg, messages_history=[], run_id=str(fence.run_id)
            )
            return await graph.ainvoke(graph_input, config, durability="sync")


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

    second = await split.answer(first, [{"type": "approve"}], AIMessage("", tool_calls=[again]))
    assert second.asked == ["current_datetime"]
    assert set(second.answers) == {"clock-1"}

    done = await split.answer(second, [{"type": "approve"}])
    assert done.asked == []
    assert set(done.answers) == {"clock-1", "clock-2"}


async def test_a_later_call_is_asked_even_when_the_model_repeats_the_call_id(split: Split) -> None:
    """Some models number their calls again from the start in every message."""
    first = await split.first(CLOCK)

    second = await split.answer(first, [{"type": "approve"}], AIMessage("", tool_calls=[CLOCK]))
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


async def test_a_run_that_was_already_waiting_still_finishes(
    split: Split, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release before this one left the approval on the node its own graph used."""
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
