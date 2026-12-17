import json
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.organization import Organization
from app.team.settings import Policy, save_policy
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions


def call(tool, key, **args):
    return AIMessage("", tool_calls=[{"id": key, "name": tool, "args": args}])


async def prepare_team(db, tmp_path, monkeypatch):
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    enable_child_instructions(monkeypatch, True)
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_split_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal(100))
    seed = await adapter.seed(db, admit_chat=True)
    from sqlalchemy import delete

    await db.execute(delete(adapter.AgentMcpToolLink).filter_by(agent_id=seed.graph.agent_id))
    ctx = seed.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {
        **(org.settings or {}),
        "features": {"agents.team_parent": True, "agents.team_peer": True},
    }
    for i, aid in enumerate((seed.graph.agent_id, seed.child_agent_id), 1):
        agent = await db.get_one(Agent, aid)
        model = await db.get_one(Model, agent.model_id)
        model.context_window, model.max_output_tokens = 1000, 100
        model.cost_per_input_token = model.cost_per_output_token = Decimal(i) / 100
        await save_policy(db, ctx, aid, Policy(revision=0, team_parent=True, team_peer=True))
    await db.commit()
    return registry, seed, adapter.resolver(seed, tmp_path)


@pytest.mark.parametrize("dynamic", [False, True])
async def test_split_returns_once(concurrent_sqlite_sessions, db, tmp_path, monkeypatch, dynamic):
    registry, seed, prepare = await prepare_team(db, tmp_path, monkeypatch)
    role = "temporary-researcher" if dynamic else seed.child_name
    observed = []
    generate = kit.GuardedScriptedModel._generate

    def step(self, messages, *args, **kwargs):
        last = messages[-1]
        observed.append(str(last.content))
        if dynamic and str(last.content) == "시장 조사":
            return ChatResult(
                generations=[
                    ChatGeneration(message=AIMessage("조사 결과 123", id="dynamic-answer"))
                ]
            )
        out = generate(self, messages, *args, **kwargs)
        if isinstance(last, ToolMessage) and last.name == "start_team_task":
            assert "task_id" in json.loads(str(last.content)), observed[-2:]
            mid = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "collect", task_id=mid)
        elif (
            isinstance(last, ToolMessage)
            and last.name == "wait_team_task"
            and last.tool_call_id == "collect"
        ):
            assert "task_id" in json.loads(str(last.content)), observed[-2:]
            mid = json.loads(str(last.content))["task_id"]
            out.generations[0].message = call("wait_team_task", "again", task_id=mid)
        return out

    monkeypatch.setattr(kit.GuardedScriptedModel, "_generate", step)
    answer = AIMessage("조사 결과 123", id="actual-child")
    scripts = {
        seed.root_model: [
            call("start_team_task", "launch", subagent_type=role, description="시장 조사"),
            AIMessage("accepted"),
            AIMessage("got"),
            AIMessage("done"),
        ],
        seed.child_model: [answer],
    }
    lease, _ = await adapter.materialize(seed, prepare, scripts)
    try:
        assert any(i.endswith(":start_team_task") for i in lease.descriptor_ids)
        assert prepare.execution_cfg
        run = await db.get_one(ConversationRun, seed.run_id, populate_existing=True)
        fence = fence_for_run(run).with_config(prepare.execution_cfg)
        await db.commit()
        with run_fence_scope(fence), post_marker_execution(str(run.id)):
            result = await lease.runnable.ainvoke(
                {"messages": list(lease.messages)}, dict(lease.config), durability="sync"
            )
        replies = [
            json.loads(str(m.content)) for m in result["messages"] if isinstance(m, ToolMessage)
        ]
        assert replies[0]["status"] == "accepted"
        assert replies[1]["result"] == "조사 결과 123"
        assert replies[2]["status"] == "already_returned" and "result" not in replies[2]
        assert sum("조사 결과 123" in text for text in observed) == 1
    finally:
        await registry.terminalize(seed.run_id)
