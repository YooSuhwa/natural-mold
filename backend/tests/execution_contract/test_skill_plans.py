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
from app.models.execution_contract import Effect, Participant
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillPlan
from app.services.execution_contract.identity import digest
from app.skills.package_hash import compute_package_tree_hash
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract.test_effects import owned


async def enabled_chat(db):
    from app.models.organization import Tenant

    run, actor, fence = await owned(db)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.settings = {
        **(tenant.settings or {}),
        "skill_verified_since": "2000-01-01T00:00:00+00:00",
        "runtime_capabilities": {"skill_approvals": "verified"},
    }
    await db.commit()
    return run, actor, fence


async def fixture(db, tmp_path, monkeypatch):
    run, actor, fence = await enabled_chat(db)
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


async def resume_worker(db, run, ctx, *, actor_id=None):
    from app.chat_recovery.fence import claim_run_owner
    from app.models.conversation_run import ConversationRun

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
        runtime_policy_version=run.runtime_policy_version,
        runtime_policy_hash=run.runtime_policy_hash,
        execution_contract_version=1,
        metadata_json=run.metadata_json,
    )
    db.add(resumed)
    await db.flush()
    query = select(Participant).filter_by(run_id=run.id)
    if actor_id is not None:
        query = query.filter_by(participant_id=actor_id)
    prior = (await db.scalars(query)).one()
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
        "wrong_binding",
        "masked_legacy",
        "wrong_digest",
        "held_during",
        "engine_missing",
        "revoked_decision",
        "company_before_consent",
    ],
)
async def test_graph_requires_separate_execution_consent(db, tmp_path, monkeypatch, action):
    from uuid import UUID

    from langgraph.checkpoint.serde.types import INTERRUPT
    from langgraph.types import Interrupt
    from sqlalchemy import event

    from app.conversation_gate.native_fields import _web_request, _web_slot
    from app.conversation_gate.policy import GatePolicy
    from app.conversation_gate.web_content import checked_web_channel
    from app.guardrails.detectors import detect
    from app.skills.execution.skill_adapters import isolated

    postal = UUID("abcde123-456a-4edc-aaaa-aaaaaaaaaaaa")

    def pin_plan(_mapper: object, _connection: object, target: SkillPlan) -> None:
        target.plan_id = postal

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
        if action == "approved":
            event.listen(SkillPlan, "before_insert", pin_plan)
        try:
            await graph.ainvoke({"messages": [("user", "clean")]}, config)
        finally:
            if action == "approved":
                event.remove(SkillPlan, "before_insert", pin_plan)
        snapshot = await graph.aget_state(config)
        [interrupt] = [i for task in snapshot.tasks for i in task.interrupts]
        assert not await db.scalar(select(Effect))
        assert interrupt.value["review_configs"][0]["allowed_decisions"] == ["approve", "reject"]
        config_row = interrupt.value["review_configs"][0]
        issued = await db.scalar(select(SkillPlan))
        assert issued and issued.call_id == config_row["skill_call_id"]
        if action == "approved":
            assert issued.plan_id == postal
            assert run.tenant_id is not None
            assert any(hit.entity == "POSTAL_CODE" for hit in detect(str(postal), ["common", "kr"]))
            ident = "a" * 32
            payload = {"review_configs": [config_row]}
            for mode in ("redact", "block"):
                policy = GatePolicy(run.tenant_id, "enforce", action=mode, surface="web_chat")
                [saved] = await checked_web_channel(
                    policy, INTERRUPT, [Interrupt(value=payload, id=ident)], set()
                )
                slot = await _web_slot(policy, {"id": ident, "value": payload})
                public = await _web_request(policy, ident, {**payload, "interrupt_id": ident})
                assert saved.value == slot["value"] == payload
                assert public["payload"] == {**payload, "interrupt_id": ident}
            assert isinstance(config_row["skill_plan"], str)
            assert all(s not in str(config_row) for s in (str(postal), issued.plan_digest))
        if action == "reject":
            config_row["skill_plan"] = [str(issued.plan_id), issued.plan_digest]
        if action in {
            "missing",
            "session",
            "call_swap",
            "wrong_binding",
            "masked_legacy",
            "wrong_digest",
        }:
            if action == "missing":
                del config_row["skill_plan"]
            elif action == "session":
                config_row["session_consent_eligible"] = True
            elif action == "wrong_binding":
                config_row["skill_plan"] = "skill-plan-" + "g" * 64
            elif action == "masked_legacy":
                config_row["skill_plan"] = ["[개인정보]", issued.plan_digest]
            elif action == "wrong_digest":
                config_row["skill_plan"] = [str(issued.plan_id), "0" * 64]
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
        if action == "company_before_consent":
            from app.models.organization import Tenant

            tenant = await db.get_one(Tenant, fence.tenant.tenant_id)
            tenant.settings = {
                **(tenant.settings or {}),
                "guardrails": {"mode": "off", "tool_risk": {"code_execution": "block"}},
            }
            await db.flush()
        if action in {"expired", "extra", "wrong_actor", "company_before_consent"}:
            with pytest.raises(service.ApprovalStale):
                await service.claim(db, claim)
            return
        await service.claim(db, claim)
        await db.commit()
        if action == "revoked_decision":
            rows[0].decisions = ["reject"]
            await db.commit()
        if action == "engine_missing":
            monkeypatch.setattr(isolated.document_images, "local_image_available", lambda _: False)
        elif not os.getenv("TEST_STUDIO_IMAGE"):
            monkeypatch.setattr(
                isolated.document_images,
                "local_image_available",
                lambda pin: pin == settings.skill_sandbox_image,
            )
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

            from app.skills.execution import skill_dispatch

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
        elif action == "engine_missing":
            with pytest.raises(ToolRecoveryBlocked, match="^skill_engine_unavailable$"):
                await graph.ainvoke(resume, config)
            assert not invocations
            assert not await db.scalar(select(Effect))
        elif action in {"held", "tamper", "off", "held_during", "revoked_decision"}:
            with pytest.raises(ToolRecoveryBlocked):
                await graph.ainvoke(resume, config)
        else:
            result = await graph.ainvoke(resume, config)
            assert result["messages"][-1].content == "done"
        if action == "approved":
            from types import SimpleNamespace

            from app.chat_recovery.receipts import blocking_receipt_code
            from app.skills.execution import skill_dispatch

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

    from app.approvals.tool_modes import ToolApprovalPlan
    from app.skills.execution.skill_approval import PrepareSkills

    _, fence, ctx, call, current = await fixture(db, tmp_path, monkeypatch)
    calls = [call, {**call, "id": "sibling"}]
    state = {"messages": [AIMessage(id="turn", content="", tool_calls=calls)]}
    policy = ToolApprovalPlan(path="chat")
    step = PrepareSkills([_create_skill_execute_tool(ctx)], policy, None)
    caplog.set_level(logging.INFO, logger="app.skills.execution.skill_approval")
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
    from app.skills.execution.skill_approval import PrepareSkills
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


async def test_review_files_survive_rolled_back_cancellation(db, tmp_path, monkeypatch):
    from app.services.skill_plan_lifecycle import cancel_pending, review_directory

    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    _, actor, _ = await owned(db)
    key = actor.request_id
    await db.commit()
    folder = review_directory(key)
    folder.mkdir(parents=True)
    (folder / "signed.preview").write_bytes(b"review")
    async with db.begin_nested() as nested:
        await cancel_pending(db, key)
        await nested.rollback()
    await db.commit()
    assert (folder / "signed.preview").read_bytes() == b"review"
    async with db.begin_nested():
        await cancel_pending(db, key)
    await db.rollback()
    assert folder.is_dir()
    async with db.begin_nested():
        await cancel_pending(db, key)
    await db.commit()
    assert not folder.exists()


@pytest.mark.parametrize("origin", ["legacy_unknown", "default", "explicit"])
async def test_snapshot_origin_is_independent_of_first_tool_risk(db, tmp_path, monkeypatch, origin):
    from app.agent_runtime.runtime_policy import resolve_runtime_policy
    from app.models.conversation import Conversation
    from app.models.skill_execution import SkillPolicySnapshot
    from app.services.conversation_runtime_policy import _persist_snapshot
    from app.skills.execution.skill_approval import PrepareSkills

    run, fence, ctx, call, _ = await fixture(db, tmp_path, monkeypatch)
    if origin != "legacy_unknown":
        policy = resolve_runtime_policy(
            None
            if origin == "default"
            else {"version": 1, "tool_approval": {"tools": {"builtin:other": {"mode": "always"}}}}
        )
        conversation = await db.get_one(Conversation, run.conversation_id)
        _persist_snapshot(conversation, policy)
        actor = await db.scalar(select(Participant).filter_by(run_id=run.id))
        assert actor
        actor.policy_version = run.runtime_policy_hash = policy.policy_hash
        await db.commit()
    with run_fence_scope(fence):
        step = PrepareSkills([_create_skill_execute_tool(ctx)], None, None)
        assert (
            await step.evaluate({"messages": [AIMessage(id="turn", content="", tool_calls=[call])]})
        )["skill_plans"]
    snapshot = await db.scalar(select(SkillPolicySnapshot))
    assert snapshot and snapshot.origin == origin
    plan = await db.scalar(select(SkillPlan))
    assert settings.skill_internal_auto
    assert plan and plan.decision == "ASK" and "explicit_execution" in plan.reasons
    assert not await db.scalar(select(Effect))


@pytest.mark.parametrize("change", ["blocked", "no_write", "rollback", "old_chat"])
async def test_company_tightening_before_preflight_overrides_older_tool_list(
    db, tmp_path, monkeypatch, change
):
    from app.approvals.tool_modes import ToolApprovalPlan
    from app.models.organization import Tenant
    from app.skills.execution.skill_approval import PrepareSkills

    _, fence, ctx, call, _ = await fixture(db, tmp_path, monkeypatch)
    step = PrepareSkills([_create_skill_execute_tool(ctx)], ToolApprovalPlan(path="chat"), None)
    tenant = await db.get_one(Tenant, fence.tenant.tenant_id)
    original = tenant.settings or {}
    updates = {
        "blocked": {"guardrails": {"mode": "off", "tool_risk": {"code_execution": "block"}}},
        "no_write": {
            "runtime_capabilities": {"skill_approvals": "verified", "artifact_write": "disabled"}
        },
        "rollback": {"runtime_capabilities": {"skill_approvals": "legacy"}},
        "old_chat": {"skill_verified_since": "2100-01-01T00:00:00+00:00"},
    }
    tenant.settings = {**original, **updates[change]}
    await db.commit()
    state = {"messages": [AIMessage(id="turn", content="", tool_calls=[call])]}
    with run_fence_scope(fence):
        for preflight in (True, False):
            denied = await step.evaluate(state, preflight=preflight)
            assert [m.status for m in denied["messages"]] == ["error"]
            assert not denied.get("skill_plans")
    assert not await db.scalar(select(SkillPlan))
    assert not await db.scalar(select(Effect))


async def test_trusted_internal_requires_known_policy_origin(db, monkeypatch):
    from app.models.execution_contract import ExecutionRequest
    from app.skills.execution import execution_plans as plans

    _, actor, fence = await enabled_chat(db)
    monkeypatch.setattr(settings, "skill_internal_auto", True)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    call = {
        "name": "export_saved_pdf",
        "args": {"filename": "보고서.docx", "version_id": str(uuid4())},
        "id": "pdf",
    }
    plan = await plans.prepare(
        db,
        fence,
        actor,
        request,
        1,
        "turn:0:0",
        call,
        plans.Target({"profile": None}, True),
        [],
        company=await plans.policy_key(db, fence.tenant.tenant_id),
    )
    assert plan.state == "waiting"
    assert plan.decision == "ASK" and "legacy_unknown" in plan.reasons

    from app.skills.execution import skill_dispatch

    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    plan.state = "approved"
    plan.decision = "AUTO"
    plan.reasons = ["verified_internal"]
    plan.plan = dict(plan.plan, decision=plan.decision, reasons=plan.reasons)
    plan.plan_digest = plans.digest(plan.plan)
    with pytest.raises(plans.ContractError, match="policy_changed"):
        await skill_dispatch.check(db, fence, actor, plan, call["name"], call["args"], None)


@pytest.mark.parametrize(
    "args",
    [
        {"filename": None, "version_id": "bad"},
        {"filename": "보고서.hwpx", "version_id": []},
        {"filename": "보고서.hwpx", "version_id": "bad"},
    ],
)
async def test_invalid_pdf_calls_are_rejected_before_file_access(db, monkeypatch, args):
    from app.services.execution_contract.identity import ContractError
    from app.skills.execution import execution_plans as plans

    _, actor, fence = await enabled_chat(db)
    fence = replace(fence, skill_policy_mode="enforce")
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")

    async def unexpected(*a, **kw):
        pytest.fail("invalid input reached file lookup")

    monkeypatch.setattr(plans.chat_revisions, "active", unexpected)
    with pytest.raises(ContractError, match="command_invalid"):
        await plans.resolve(db, fence, actor, "export_saved_pdf", args, None)
