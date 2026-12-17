import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolCall
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.approvals import service
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, reserve_dispatch
from app.config import settings
from app.marketplace import skill_execution_profiles as intake
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.models.execution_contract import Effect
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillPlan
from app.services.execution_contract.identity import digest
from app.skills.package_hash import compute_package_tree_hash
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract.test_effects import owned


async def fixture(db, tmp_path, monkeypatch):
    run, actor, fence = await owned(db)
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(
        settings, "skill_sandbox_image", os.environ.get("TEST_STUDIO_IMAGE", "sha256:" + "f" * 64)
    )
    folder = tmp_path / "skills" / "renamed"
    (folder / "scripts").mkdir(parents=True)
    (folder / "scripts" / "clean.py").write_text('print("ok")')
    sha = compute_package_tree_hash(folder)
    skill = Skill(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        user_id=run.user_id,
        kind="package",
        content_hash=sha,
        current_revision_id=uuid4(),
        name="clean",
        slug="renamed",
    )
    db.add(skill)
    await db.flush()
    db.add(AgentSkillLink(agent_id=run.agent_id, skill_id=skill.id))
    await db.commit()
    assert skill.current_revision_id and run.tenant_id
    verdict = intake.Inspection(
        uuid4(),
        skill.current_revision_id,
        uuid4(),
        "v1",
        sha,
        "a" * 64,
        "b" * 64,
        "c" * 64,
        "d" * 64,
        "allowed",
        datetime.now(UTC) + timedelta(hours=1),
    )
    current = [verdict]

    async def read(*_):
        return current[0]

    monkeypatch.setattr(intake, "read_inspection", read)
    descriptor = SkillRuntimeDescriptor(
        skill.id,
        skill.slug,
        skill.name,
        "",
        folder,
        folder,
        revision_id=skill.current_revision_id,
        installed_sha256=sha,
        inspection_digest=digest(verdict.evidence()),
    )
    ctx = SkillToolContext(
        str(run.conversation_id),
        tmp_path / "out",
        folder.parent,
        {"renamed": descriptor},
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=run.tenant_id,
        goal_sandbox_run_id=str(run.id),
    )
    call = ToolCall(
        name="execute_in_skill",
        args={
            "command": "python scripts/clean.py",
            "skill_directory": f"/runtime/{run.conversation_id}/skills/renamed/",
        },
        id="call",
        type="tool_call",
    )
    return run, fence, ctx, call, current


async def resume_worker(db, run, ctx):
    from app.chat_recovery.fence import claim_run_owner
    from app.models.conversation_run import ConversationRun
    from app.models.execution_contract import Participant

    run.status = "interrupted"
    run.is_active = False
    await db.flush()
    resumed = ConversationRun(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        user_id=run.user_id,
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        status="running",
        is_active=True,
        source="resume",
        run_source=run.run_source,
        parent_run_id=run.id,
        runtime_policy_version=1,
        execution_contract_version=1,
        metadata_json=run.metadata_json,
    )
    db.add(resumed)
    await db.flush()
    prior = await db.scalar(select(Participant).filter_by(run_id=run.id))
    db.add(
        Participant(
            **{
                col.name: getattr(prior, col.name)
                for col in Participant.__table__.columns
                if col.name not in {"run_id", "participant_id"}
            },
            run_id=resumed.id,
        )
    )
    next_fence = claim_run_owner(resumed, "worker2")
    ctx.goal_sandbox_run_id = str(resumed.id)
    await db.flush()
    return resumed, next_fence


@pytest.mark.parametrize(
    "action",
    [
        "approved",
        "held",
        "tamper",
        "changed",
        "reject",
        "expired",
        "off",
        "extra",
        "missing",
        "session",
        "wrong_actor",
        "call_swap",
        "held_during",
    ],
)
async def test_graph_requires_separate_execution_consent(db, tmp_path, monkeypatch, action):
    from app.agent_runtime.skill_adapters import isolated

    run, fence, ctx, call, current = await fixture(db, tmp_path, monkeypatch)
    invocations = []
    container = isolated.container

    async def record(engine, root, argv):
        assert engine == settings.skill_sandbox_image
        assert argv == ["scripts/clean.py"]
        assert (root / "package" / argv[0]).read_bytes() == b'print("ok")'
        invocations.append(tuple(argv))
        if action == "held_during":
            current[0] = replace(current[0], hold_state="held")
        if os.getenv("TEST_STUDIO_IMAGE"):
            return await container(engine, root, argv)
        return b""

    monkeypatch.setattr(isolated, "container", record)
    model = ScriptedModel(
        responses=[AIMessage(id="one", content="", tool_calls=[call]), AIMessage("done")]
    )
    config = {"configurable": {"thread_id": ctx.thread_id}}
    with run_fence_scope(fence):
        graph = build_agent(
            model,
            [_create_skill_execute_tool(ctx)],
            "clean",
            checkpointer=MemorySaver(),
            interrupt_on={"execute_in_skill": True},
        )
        await graph.ainvoke({"messages": [("user", "clean")]}, config)
        snapshot = await graph.aget_state(config)
        [interrupt] = [i for task in snapshot.tasks for i in task.interrupts]
        assert not await db.scalar(select(Effect))
        assert interrupt.value["review_configs"][0]["allowed_decisions"] == ["approve", "reject"]
        if action in {"missing", "session", "call_swap"}:
            config_row = interrupt.value["review_configs"][0]
            if action == "missing":
                del config_row["skill_plan"]
            elif action == "session":
                config_row["session_consent_eligible"] = True
            else:
                config_row["skill_call_id"] = "swapped"
            with pytest.raises(service.ApprovalStale):
                await service.record_pending(
                    db,
                    run,
                    [service.PendingInterrupt(interrupt.id, interrupt.value)],
                    origin=service.RunOrigin(agent_name="test"),
                )
            return
        rows = await service.record_pending(
            db,
            run,
            [service.PendingInterrupt(interrupt.id, interrupt.value)],
            origin=service.RunOrigin(agent_name="test"),
        )
        assert len(rows) == 1
        plan = await db.scalar(select(SkillPlan))
        assert plan.state == "waiting" and "scripts/clean" not in str(plan.plan)
        if action == "expired":
            rows[0].expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.flush()
        choice = "reject" if action == "reject" else "approve"
        resumed, next_fence = await resume_worker(db, run, ctx)
        claim = service.Claim(run.id, {interrupt.id: [choice]}, "chat", run.user_id, resumed.id)
        if action == "extra":
            claim = replace(claim, decisions={interrupt.id: ["approve", "approve"]})
        if action == "wrong_actor":
            claim = replace(claim, decisions={interrupt.id: ["reject"]}, actor_id=uuid4())
        if action in {"expired", "extra", "wrong_actor"}:
            with pytest.raises(service.ApprovalStale):
                await service.claim(db, claim)
            return
        await service.claim(db, claim)
        await db.commit()
        if action == "held":
            current[0] = replace(current[0], hold_state="held")
        if action == "tamper":
            (ctx.runtime_root / "renamed" / "scripts" / "clean.py").write_text("raise RuntimeError")
        if action == "off":
            monkeypatch.setattr(settings, "skill_policy_mode", "legacy")
    with run_fence_scope(next_fence):
        resume = Command(resume={"decisions": [{"type": choice}]})
        if action == "changed":
            from types import SimpleNamespace

            from app.agent_runtime import skill_dispatch

            different = {**call["args"], "command": "python scripts/other.py"}
            request = SimpleNamespace(
                tool_call={**call, "args": different},
                state=snapshot.values,
                tool=_create_skill_execute_tool(ctx),
            )
            with pytest.raises(ToolRecoveryBlocked):
                await skill_dispatch.invoke(
                    next_fence,
                    ToolDispatch("call", "execute_in_skill", digest(different), False),
                    request,
                    lambda req: pytest.fail("modified command ran"),
                )
        elif action in {"held", "tamper", "off", "held_during"}:
            with pytest.raises(ToolRecoveryBlocked):
                await graph.ainvoke(resume, config)
        else:
            result = await graph.ainvoke(resume, config)
            assert result["messages"][-1].content == "done"
        if action == "approved":
            from types import SimpleNamespace

            from app.agent_runtime import skill_dispatch
            from app.chat_recovery.receipts import blocking_receipt_code

            assert await blocking_receipt_code(db, resumed.id) is None
            effect = await db.scalar(select(Effect))
            request = SimpleNamespace(
                tool_call=call, state=snapshot.values, tool=_create_skill_execute_tool(ctx)
            )
            prior = await skill_dispatch.invoke(
                next_fence,
                ToolDispatch("call", "execute_in_skill", effect.args_digest, False),
                request,
                lambda req: pytest.fail("duplicate ran"),
            )
            assert prior.content == result["messages"][-2].content
        if action == "held_during":
            assert len(invocations) == 1
            assert not await db.scalar(select(Effect).filter_by(state="completed"))
            return
        assert len(invocations) == int(action == "approved")
        effects = (await db.scalars(select(Effect))).all()
        assert [e.state for e in effects] == (["completed"] if action == "approved" else [])


async def test_v1_cannot_dispatch_a_skill_without_its_approved_plan(db):
    from dataclasses import replace

    _, _, fence = await owned(db)
    fence = replace(fence, skill_policy_mode="enforce")
    with pytest.raises(ToolRecoveryBlocked):
        await reserve_dispatch(fence, ToolDispatch("call", "execute_in_skill", "a" * 64, False))


async def test_retire_plan_keeps_evidence_not_payload(db, tmp_path, monkeypatch):
    from app.models.skill_execution import SkillPlanRun
    from app.services.conversation_run_state import transition_run
    from app.services.execution_contract.identity import Scope
    from app.services.execution_contract.operations import retire_references

    run, fence, ctx, call, _ = await fixture(db, tmp_path, monkeypatch)
    model = ScriptedModel(responses=[AIMessage(id="one", content="", tool_calls=[call])])
    with run_fence_scope(fence):
        graph = build_agent(
            model,
            [_create_skill_execute_tool(ctx)],
            "clean",
            checkpointer=MemorySaver(),
            interrupt_on={"execute_in_skill": True},
        )
        await graph.ainvoke(
            {"messages": [("user", "clean")]}, {"configurable": {"thread_id": ctx.thread_id}}
        )
    plan = await db.scalar(select(SkillPlan))
    evidence = plan.plan_digest
    await transition_run(db, run, "failed")
    await db.commit()
    await db.refresh(plan)
    assert plan.state == "canceled"
    assert run.tenant_id
    await retire_references(
        db,
        Scope(run.tenant_id, run.org_id),
        plan.request_id,
        retain_until=datetime.now(UTC),
        owner_delete=True,
    )
    await db.commit()
    await db.refresh(plan)
    assert plan.plan_digest == evidence and plan.root_run_id is None
    assert not await db.scalar(select(SkillPlanRun))


async def test_compare_and_parallel_same_arguments(db, tmp_path, monkeypatch, caplog):
    import logging

    from app.agent_runtime.skill_approval import PrepareSkills
    from app.approvals.tool_modes import ToolApprovalPlan

    _, fence, ctx, call, current = await fixture(db, tmp_path, monkeypatch)
    calls = [call, {**call, "id": "sibling"}]
    state = {"messages": [AIMessage(id="turn", content="", tool_calls=calls)]}
    policy = ToolApprovalPlan(path="chat")
    step = PrepareSkills([_create_skill_execute_tool(ctx)], policy, None)
    caplog.set_level(logging.INFO, logger="app.agent_runtime.skill_approval")
    with run_fence_scope(replace(fence, skill_policy_mode="compare")):
        assert not policy.acts
        assert await step.evaluate(state) is None
        assert caplog.text.count("candidate=ASK") == 2
        assert "scripts/clean" not in caplog.text
        assert not await db.scalar(select(SkillPlan))
        assert not await db.scalar(select(Effect))
    with run_fence_scope(fence):
        assert policy.acts
        assert not (await step.evaluate(state, preflight=True))["messages"]
        assert not await db.scalar(select(SkillPlan))
        prepared = await step.evaluate(state)
        assert len({v[0] for v in prepared["skill_plans"].values()}) == 2
        assert sorted((await db.scalars(select(SkillPlan.slot))).all()) == ["turn:0:0", "turn:1:0"]
        assert not await db.scalar(select(Effect))
        current[0] = replace(current[0], decision_digest="e" * 64)
        assert len((await step.evaluate(state, preflight=True))["messages"]) == 2


async def test_preflight_refuses_missing_d_and_legacy_recheck_is_read_only(
    db, tmp_path, monkeypatch
):
    from app.agent_runtime.skill_approval import PrepareSkills
    from app.storage import paths

    run, fence, ctx, call, current = await fixture(db, tmp_path, monkeypatch)
    skill_id = ctx.descriptors["renamed"].id
    skill = await db.get_one(Skill, skill_id)
    skill.storage_path = "skills/renamed"
    sha = skill.content_hash
    await db.commit()
    monkeypatch.setattr(paths, "run_data_path_or_none", lambda *_: ctx.runtime_root / "renamed")

    async def page(after=None):
        assert run.agent_id
        return await intake.review_installed(db, fence, run.agent_id, limit=1, after=after)

    assert await page() == await page() == [(skill_id, "unregistered")]
    assert not await page(skill_id)

    async def missing(*args):
        return None

    monkeypatch.setattr(intake, "read_inspection", missing)
    assert await page() == [(skill_id, "inspection_missing")]
    state = {"messages": [AIMessage(id="turn", content="", tool_calls=[call])]}
    with run_fence_scope(fence):
        step = PrepareSkills([_create_skill_execute_tool(ctx)], None, None)
        result = await step.evaluate(state, preflight=True)
        assert result["messages"][0].status == "error"
        assert not await db.scalar(select(SkillPlan))
        assert not await db.scalar(select(Effect))
        assert skill.content_hash == sha
