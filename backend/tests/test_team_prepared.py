import asyncio
import json
from collections import defaultdict
from decimal import Decimal
from functools import wraps
from itertools import pairwise

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.organization import Organization
from app.models.team import Message, Task
from app.team.live import TeamModelMiddleware
from app.team.settings import TeamPolicy, save_policy
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions
from tests.test_team_slot import call, record_requests

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


async def seed_team(db, monkeypatch, *, enabled=True, budget=True, peer=False):
    """An agent and its subagent that may talk to each other."""
    from app.config import settings
    from app.models.agent import Agent
    from app.models.model import Model

    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100") if budget else None)
    kit.meter_scripted_team(monkeypatch)
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    enable_child_instructions(monkeypatch, True)
    seeded = await adapter.seed(db, admit_chat=True)
    for actor in (seeded.graph.agent_id, seeded.child_agent_id):
        agent = await db.get_one(Agent, actor)
        priced = await db.get_one(Model, agent.model_id)
        priced.context_window, priced.max_output_tokens = 1000, 100
        priced.cost_per_input_token = priced.cost_per_output_token = Decimal("0.01")
    ctx = seeded.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": True, "agents.team_peer": peer},
    }
    await db.flush()
    for actor in [seeded.graph.agent_id, seeded.child_agent_id]:
        await save_policy(
            db, ctx, actor, TeamPolicy(revision=0, team_parent=enabled, team_peer=peer)
        )
    await db.commit()
    return registry, seeded


@pytest.mark.parametrize(("enabled", "budget"), [(True, True), (False, True), (True, False)])
async def test_active_prepared_team(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, enabled, budget
):
    registry, seeded = await seed_team(db, monkeypatch, enabled=enabled, budget=budget)
    prepare = adapter.resolver(seeded, tmp_path)
    seen = []
    generate = kit.GuardedScriptedModel._generate

    def model(self, messages, *args, **kwargs):
        if self._tag == seeded.root_model:
            seen.append(str(messages[-1].content))
        messages = plain_tool_results(messages)
        output = generate(self, messages, *args, **kwargs)
        if isinstance(messages[-1], ToolMessage) and messages[-1].name == "list_teammates":
            actor = json.loads(messages[-1].text)[0]["id"]
            output.generations[0].message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "report",
                        "name": "send_team_message",
                        "args": {"to": actor, "kind": "report", "text": "조사 결과 전달"},
                    }
                ],
            )
        return output

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", model)
    scripts = {
        seeded.root_model: [kit.task_call(seeded.child_name, "t1"), AIMessage("done")],
        seeded.child_model: [
            AIMessage(
                content="", tool_calls=[{"id": "list1", "name": "list_teammates", "args": {}}]
            ),
            AIMessage("prepare"),
            AIMessage("ready"),
        ],
    }
    lease, _ = await adapter.materialize(seeded, prepare, scripts)
    try:
        run = await db.get_one(ConversationRun, seeded.run_id, populate_existing=True)
        assert run.execution_contract_version == 1
        assert any("list_teammates" in i for i in lease.descriptor_ids) == (enabled and budget)
        if not enabled or not budget:
            assert not any("team_message" in i for i in lease.descriptor_ids)
            return
        assert not any(
            i.startswith("tool:root/general-purpose:")
            and i.endswith((":send_team_message", ":reply_team_message", ":list_teammates"))
            for i in lease.descriptor_ids
        )
        assert prepare.execution_cfg
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            await lease.runnable.ainvoke({"messages": list(lease.messages)}, dict(lease.config))
        tasks = (await db.scalars(select(Task))).all()
        assert len(tasks) == 2
        receipt = (
            await db.scalars(
                select(ConversationRunToolReceipt).filter_by(tool_name="list_teammates")
            )
        ).one()
        assert str(next(t.id for t in tasks if not t.number)) in receipt.result_json["content"]
        report = (await db.scalars(select(Message))).one()
        assert "조사 결과 전달" in seen[-1]
        assert report.state == "consumed" and report.model_event_id
    finally:
        await registry.terminalize(seeded.run_id)


async def test_a_message_stays_where_the_subagent_first_read_it(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch
):
    """The second message arrives with an answer that is empty and has to be asked for again."""
    registry, seeded = await seed_team(db, monkeypatch, peer=True)
    prepare = adapter.resolver(seeded, tmp_path)
    requests = record_requests(monkeypatch)
    generate = kit.GuardedScriptedModel._agenerate
    asked = defaultdict(asyncio.Event)
    waits = {("조사", 1): ("분석", 1), ("조사", 3): ("분석", 3)}
    waits |= {("분석", 2): ("조사", 3), ("분석", 3): ("조사", 4)}
    words = {("조사", 2): "국내만", ("조사", 3): "추가 자료"}
    looks = {("조사", 1), ("분석", 1), ("분석", 2), ("분석", 3)}

    def heard(work):
        return [one for one in requests if one[1] == ("human", work)]

    @wraps(generate)
    async def step(self, messages, *args, **kwargs):
        result = await generate(self, messages, *args, **kwargs)
        if self._tag != seeded.child_model:
            return result
        now = messages[1].content, len(heard(messages[1].content))
        asked[now].set()
        if now in waits:
            await asked[waits[now]].wait()
        answer = AIMessage("" if now == ("분석", 4) else "ready")
        if now in looks:
            answer = call("list_teammates")
        elif now in words:
            [listed] = [one for one in plain_tool_results(messages) if one.name == "list_teammates"]
            peer = json.loads(str(listed.content))[-1]["id"]
            answer = call("send_team_message", to=peer, kind="share", text=words[now])
        for one in answer.tool_calls:
            one["id"] = "-".join(map(str, now))
        result.generations[0].message = answer
        return result

    send = TeamModelMiddleware.awrap_model_call

    async def retried(self, request, handler):
        answer = await send(self, request, handler)
        said = answer.result[-1]
        if isinstance(said, AIMessage) and not said.text and not said.tool_calls:
            answer = await send(self, request, handler)
        return answer

    monkeypatch.setattr(kit.GuardedScriptedModel, "_agenerate", step)
    monkeypatch.setattr(TeamModelMiddleware, "awrap_model_call", retried)
    both = [
        {
            "name": "task",
            "id": work,
            "args": {"description": work, "subagent_type": seeded.child_name},
        }
        for work in ("분석", "조사")
    ]
    scripts = {
        seeded.root_model: [AIMessage(content="", tool_calls=both), AIMessage("done")],
        seeded.child_model: [AIMessage(f"step {number}") for number in range(9)],
    }
    lease, _ = await adapter.materialize(seeded, prepare, scripts)
    try:
        run = await db.get_one(ConversationRun, seeded.run_id, populate_existing=True)
        assert prepare.execution_cfg
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            async with asyncio.timeout(60):
                await lease.runnable.ainvoke({"messages": list(lease.messages)}, dict(lease.config))
    finally:
        await registry.terminalize(seeded.run_id)

    analysis = heard("분석")
    assert len(analysis) == 5 and analysis[4] == analysis[3]
    for before, after in pairwise(analysis):
        assert after[: len(before)] == before
    for shared, times in (("국내만", [0, 0, 1, 1, 1]), ("추가 자료", [0, 0, 0, 1, 1])):
        assert [sum(shared in said for _, said in one) for one in analysis] == times


def test_implicit_child_cannot_inherit_team_tools():
    from app.agent_runtime.deep_agent_factory import _child_tools
    from app.team.tools import tools

    assert not _child_tools(tools(child=False))
    assert not _child_tools(tools(child=True, independent=True))
