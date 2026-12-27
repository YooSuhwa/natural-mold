import json
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.agent_runtime.e2e_scripted_model import plain_tool_results
from app.agent_runtime.runtime_hydration_guard import post_marker_execution
from app.chat_recovery.fence import fence_for_run, run_fence_scope
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.organization import Organization
from app.models.team import Message, Task
from app.team.settings import TeamPolicy, save_policy
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz import prepared_materialization_testkit as kit
from tests.feature_setting_helpers import enable_child_instructions

pytestmark = pytest.mark.usefixtures("enable_team_messaging")


@pytest.mark.parametrize(("enabled", "budget"), [(True, True), (False, True), (True, False)])
async def test_active_prepared_team(
    concurrent_sqlite_sessions, db, tmp_path, monkeypatch, enabled, budget
):
    from app.config import settings
    from app.models.agent import Agent
    from app.models.model import Model

    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100") if budget else None)
    kit.meter_scripted_team(monkeypatch)
    registry = kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    enable_child_instructions(monkeypatch, True)
    seeded = await adapter.seed(db, admit_chat=True)
    root = await db.get_one(Agent, seeded.graph.agent_id)
    priced = await db.get_one(Model, root.model_id)
    priced.context_window, priced.max_output_tokens = 1000, 100
    priced.cost_per_input_token = priced.cost_per_output_token = Decimal("0.01")
    ctx = seeded.graph.context
    org = await db.get_one(Organization, ctx.org_id)
    org.settings = {**(org.settings or {}), "features": {"agents.team_parent": True}}
    await db.flush()
    for actor in [seeded.graph.agent_id, seeded.child_agent_id]:
        await save_policy(
            db, ctx, actor, TeamPolicy(revision=0, team_parent=enabled, team_peer=False)
        )
    await db.commit()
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


def test_implicit_child_cannot_inherit_team_tools():
    from app.agent_runtime.deep_agent_factory import _child_tools
    from app.team.tools import tools

    assert not _child_tools(tools(child=False))
    assert not _child_tools(tools(child=True, independent=True))
