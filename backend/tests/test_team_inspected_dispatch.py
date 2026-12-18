"""Carry an inspected marketplace version across approval, handoff and a team reply."""

import os
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, ToolCall
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.approvals import service
from app.authz.execution_pins import credential_pins
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import blocking_receipt_code
from app.config import settings
from app.marketplace import skill_execution_profiles as profiles
from app.marketplace.skill_runtime import build_skill_runtime_context
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import ChargeLink, Participant
from app.models.skill_execution import SkillPlan
from app.services import chat_service
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.execution_contract.identity import ContractError
from app.skills.execution import skill_images as images
from app.team.messages import send
from app.team.tools import tools
from tests.agent_runtime.test_chat_recovery_identity import _config
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract.test_inspected_dispatch import connected_image
from tests.execution_contract.test_skill_plans import resume_worker
from tests.execution_contract.test_skill_sequence import Pictures
from tests.test_chat_recovery_tool_receipts import request
from tests.test_skill_plan_contract import PHOTO
from tests.test_team_messages import members


async def test_inspected_image_command_and_team_reply_share_one_request(
    client, db, tmp_path, monkeypatch
):
    run, actor, fence, skill, cred, inspection, _ = await connected_image(
        client, db, tmp_path, monkeypatch
    )
    assert run.agent_id
    provider = Pictures()
    provider.binding = (cred.id, cred.connection_revision)
    provider.engine = settings.document_studio_image
    monkeypatch.setattr(settings, "skill_image_consent", True)
    monkeypatch.setattr(settings, "skill_image_providers", [provider.name])
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=provider))
    if not os.getenv("TEST_STUDIO_IMAGE"):

        async def capture(service, tree, params, raw):
            assert "scripts/generate_image.py" in tree and not raw
            return {
                "url": service.base_url + "/images/generations",
                "payload": params,
                "model": service.model,
                "prompt": params["prompt"],
            }

        monkeypatch.setattr(images, "capture", capture)
    run.run_source = "CHAT"
    run.metadata_json = {"skill_policy_mode": "enforce"}
    agent = await chat_service.get_run_agent_with_tools(db, run.agent_id, fence.tenant)
    assert agent
    runtime = await prepare_authorized_runtime(
        agent, context=fence.tenant, path="chat", db=db, identity=None
    )
    cfg = replace(
        _config(),
        org_context=fence.tenant,
        user_id=str(run.user_id),
        credential_subject_user_id=str(run.user_id),
        agent_id=str(run.agent_id),
        thread_id=str(run.conversation_id),
        tools_config=[],
        resolved_model_credential_id=None,
        agent_skills=runtime.agent_skills,
        access_plan=runtime.plan,
    )
    pins = credential_pins(cfg)
    assert len(pins) == 1
    fence = replace(fence, skill_policy_mode="enforce", credentials=pins)
    cfg.agent_skills = await profiles.checked_mounts(cfg, fence, db)
    assert len(cfg.agent_skills) == 1
    ctx = build_skill_runtime_context(cfg, data_dir=tmp_path)
    ctx.goal_sandbox_run_id = str(run.id)
    await profiles.check_mounted_access(db, cfg, fence, ctx)
    await db.commit()
    call = ToolCall(
        name="execute_in_skill",
        args={
            "command": f'python scripts/generate_image.py --prompt "{PHOTO[0]}"',
            "skill_directory": f"/runtime/{ctx.thread_id}/skills/{skill.slug}/",
        },
        id="photo",
        type="tool_call",
    )
    model = ScriptedModel(
        responses=[AIMessage(id="start", content="", tool_calls=[call]), AIMessage("done")]
    )
    config = {"configurable": {"thread_id": ctx.thread_id}}
    with run_fence_scope(fence):
        graph = build_agent(
            model,
            [_create_skill_execute_tool(ctx)],
            "test",
            checkpointer=MemorySaver(),
            interrupt_on={"execute_in_skill": True},
        )
        await graph.ainvoke({"messages": [("user", "image")]}, config)
        snapshot = await graph.aget_state(config)
        (interrupt,) = [i for task in snapshot.tasks for i in task.interrupts]
        assert not provider.sent
        (row,) = await service.record_pending(
            db,
            run,
            [service.PendingInterrupt(interrupt.id, interrupt.value)],
            origin=service.RunOrigin(agent_name="test"),
        )
        assert row.actions[0]["cost_preview"]["max_total"] == "0.04000000"
        plan = (await db.scalars(select(SkillPlan))).one()
        assert plan.request_id == actor.request_id
        assert plan.plan["target"]["inspection"] == inspection.evidence()
        from app.services.execution_contract.admission import consume, request_for_run, transition
        from app.services.execution_contract.chat import _resume

        run.interrupt_id = interrupt.id
        resumed, current = await resume_worker(db, run, ctx)
        resumed.interrupt_id = interrupt.id
        await transition(db, run)
        original = await request_for_run(db, run.id)
        assert original
        decision = await _resume(db, original, run.id, interrupt.id)
        assert await consume(db, original, decision, resumed.id) == resumed.id
        current = replace(current, credentials=pins)
        await service.claim(
            db, service.Claim(run.id, {interrupt.id: ["approve"]}, "chat", run.user_id, resumed.id)
        )
        await db.commit()
    with run_fence_scope(current):
        result = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config)
        assert result["messages"][-1].content == "done"
        assert len(provider.sent) == 1
        parent = (await db.scalars(select(Participant).filter_by(run_id=resumed.id))).one()
        assert parent.request_id == actor.request_id
        root, child = await members(db, resumed, parent, current, 1, pins, child_credentials=())
        current = root.fence
        q = await send(db, child, "scope", "question", "확인됐나요?", to=root.task_id)
        await db.commit()
        tool = next(t for t in tools(child=False) if t.name == "reply_team_message")
        req = request(tool, question_id=str(q.id), text="확인했습니다")
        middleware = RecoveryToolMiddleware()
        with run_fence_scope(current):
            reply = await middleware.awrap_tool_call(req, lambda r: tool.ainvoke(r.tool_call))
            replay = await middleware.awrap_tool_call(req, lambda r: pytest.fail("duplicate reply"))
        assert replay == reply
        receipts = (
            await db.scalars(select(ConversationRunToolReceipt).filter_by(run_id=resumed.id))
        ).all()
        assert sorted(r.tool_name for r in receipts) == ["execute_in_skill", "reply_team_message"]
        assert not await blocking_receipt_code(
            db, resumed.id, team_fence=current, recovery_run=resumed
        )
        assert (await db.scalars(select(ChargeLink.amount))).all() == [Decimal("0.034")]
        cred.status = "revoked"
        await db.commit()
        with pytest.raises(ContractError):
            await send(db, child, "after", "question", "회신?", to=root.task_id)
        assert len(provider.sent) == 1
