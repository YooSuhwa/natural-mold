"""Run an uploaded package through intake, mounting, approval, dispatch and replay."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, ToolCall
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.approvals import service
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked
from app.config import settings
from app.marketplace import skill_execution_profiles as profiles
from app.marketplace.skill_runtime import build_skill_runtime_context
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.execution_contract import Effect
from app.models.skill import AgentSkillLink, Skill
from app.models.skill_execution import SkillPlan
from app.models.skill_intake import SkillInspection
from app.skills.execution import skill_dispatch
from app.skills.execution.skill_adapters import isolated
from app.skills.intake import evidence, scanner, workflow
from app.skills.runtime_dict import to_runtime_dict
from tests.authz.runtime_prototype import ScriptedModel
from tests.execution_contract.test_skill_plans import enabled_chat, resume_worker
from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup


async def installed(client, db, tmp_path, monkeypatch):
    await setup(db, client, monkeypatch, tmp_path)
    run, actor, fence = await enabled_chat(db)
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(
        settings, "skill_sandbox_image", os.getenv("TEST_STUDIO_IMAGE", "sha256:" + "1" * 64)
    )
    if not os.getenv("SKILL_INSPECTOR_IMAGE"):
        monkeypatch.setattr(scanner, "scan", safe)
    package = workflow.pack(
        [("SKILL.md", TEXT["content"].encode()), ("scripts/clean.py", b'print("ok")')]
    )
    res = await client.post(
        ROOT + "/attachment-files", headers=KEY, files={"file": ("memo.skill", package)}
    )
    assert res.status_code == 201, res.text
    res = await client.post(
        ROOT + "/attachment",
        headers=KEY,
        json={"upload_id": res.json()["upload_id"], "purpose": "install"},
    )
    assert res.status_code == 202, res.text
    url = ROOT + "/" + res.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view.get("decision") in {"allow", "confirm"}, view
    approval = {k: view[k] for k in ("report_digest", "decision_digest")}
    res = await client.post(url + "/commit", headers=KEY, json={**approval, "confirmed": True})
    assert res.status_code == 201, res.text
    skill = await db.get_one(Skill, UUID(res.json()["skill_id"]))
    db.add(AgentSkillLink(skill_id=skill.id, agent_id=run.agent_id))
    await db.commit()
    proof = await evidence.verify(db, fence.tenant, skill, required=True)
    assert proof
    cfg = AgentConfig(
        provider="fake",
        model_name="fake-chat",
        api_key=None,
        base_url=None,
        system_prompt="clean",
        tools_config=[],
        agent_id=str(actor.actor_agent_id),
        user_id=str(run.user_id),
        org_context=fence.tenant,
        agent_skills=[
            {
                **to_runtime_dict(skill),
                "inspection": proof.plan(),
                "execution_profile": skill.execution_profile,
            }
        ],
        thread_id=str(fence.conversation_id),
        credential_subject_user_id=str(run.user_id),
    )
    cfg.agent_skills = await profiles.checked_mounts(cfg, fence, db)
    assert len(cfg.agent_skills) == 1
    ctx = build_skill_runtime_context(cfg, data_dir=tmp_path)
    ctx.goal_sandbox_run_id = str(run.id)
    await evidence.guard_runtime(db, fence.tenant, cfg.agent_skills, ctx)
    await profiles.check_mounted_access(db, cfg, fence, ctx)
    await db.commit()
    return run, fence, ctx, proof, skill.slug


async def _tells_that_it_failed(*_: object) -> str:
    return "Error: 파일을 만들지 못했습니다."


@pytest.mark.parametrize(
    "action", ["approve", "fails", "reject", "expired", "changed", "off", "held"]
)
async def test_installation_never_implies_command_approval(
    client, db, tmp_path, monkeypatch, action
):
    run, fence, ctx, proof, slug = await installed(client, db, tmp_path, monkeypatch)
    calls = []
    container = isolated.container

    async def invoke(engine, root, argv):
        assert argv == ["scripts/clean.py"]
        assert (root / "package" / argv[0]).read_bytes() == b'print("ok")'
        calls.append(argv)
        return await container(engine, root, argv) if os.getenv("TEST_STUDIO_IMAGE") else b""

    monkeypatch.setattr(isolated, "container", invoke)
    if not os.getenv("TEST_STUDIO_IMAGE"):
        monkeypatch.setattr(
            isolated.document_images,
            "local_image_available",
            lambda pin: pin == settings.skill_sandbox_image,
        )
    call = ToolCall(
        name="execute_in_skill",
        args={
            "command": "python scripts/clean.py",
            "skill_directory": f"/runtime/{ctx.thread_id}/skills/{slug}/",
        },
        id="clean",
        type="tool_call",
    )
    model = ScriptedModel(
        responses=[AIMessage(id="start", content="", tool_calls=[call]), AIMessage("done")]
    )
    config = {"configurable": {"thread_id": ctx.thread_id}}
    tool = _create_skill_execute_tool(ctx)
    with run_fence_scope(fence):
        graph = build_agent(
            model,
            [tool],
            "clean",
            checkpointer=MemorySaver(),
            interrupt_on={"execute_in_skill": True},
        )
        await graph.ainvoke({"messages": [("user", "clean")]}, config)
        snapshot = await graph.aget_state(config)
        [interrupt] = [i for task in snapshot.tasks for i in task.interrupts]
        assert not calls and not await db.scalar(select(Effect))
        rows = await service.record_pending(
            db,
            run,
            [service.PendingInterrupt(interrupt.id, interrupt.value)],
            origin=service.RunOrigin(agent_name="test"),
        )
        assert len(rows) == 1
        plan = (await db.scalars(select(SkillPlan))).one()
        assert plan.state == "waiting"
        inspection = plan.plan["target"]["inspection"]
        assert inspection["origin"] == proof.plan()
        assert inspection["source_version"] == proof.version_pin
        assert inspection["intake_id"] == str(proof.intake_id)
        assert inspection["hold_state"] == proof.hold_state
        choice = "reject" if action == "reject" else "approve"
        resumed, next_fence = await resume_worker(db, run, ctx)
        await service.claim(
            db, service.Claim(run.id, {interrupt.id: [choice]}, "chat", run.user_id, resumed.id)
        )
        await db.commit()
        if action == "expired":
            item = await db.get_one(SkillInspection, proof.inspection_id)
            item.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif action == "held":
            from app.models.skill_intake import SkillInstallation

            link = await db.get_one(SkillInstallation, proof.installation_id)
            link.hold_state = "pending"
        elif action == "changed":
            (ctx.runtime_root / slug / "scripts" / "clean.py").write_text("raise RuntimeError")
        elif action == "off":
            monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
        elif action == "fails":
            monkeypatch.setattr(skill_dispatch, "execute", _tells_that_it_failed)
        await db.commit()
    with run_fence_scope(next_fence):
        resume = Command(resume={"decisions": [{"type": choice}]})
        if action in {"approve", "fails", "reject"}:
            result = await graph.ainvoke(resume, config)
            assert result["messages"][-1].content == "done"
        else:
            with pytest.raises(ToolRecoveryBlocked):
                await graph.ainvoke(resume, config)
        effect = await db.scalar(select(Effect))
        receipt = await db.scalar(select(ConversationRunToolReceipt))
        if action == "fails":
            assert effect and effect.state == "completed"
            assert receipt and receipt.outcome == "tool_error"
        elif action == "approve":
            assert effect and effect.state == "completed"
            assert receipt and receipt.outcome == "success"
            cached = await skill_dispatch.invoke(
                next_fence,
                ToolDispatch("clean", "execute_in_skill", effect.args_digest, False),
                SimpleNamespace(tool_call=call, state=snapshot.values, tool=tool),
                lambda req: pytest.fail("second dispatch"),
            )
            assert cached.content == result["messages"][-2].content
        else:
            assert not effect
        assert len(calls) == int(action == "approve")


async def connected_image(client, db, tmp_path, monkeypatch, *, reviewed=True):
    from app.authz.execution_access import Pins
    from app.credentials.tenant_encryption import seal
    from app.marketplace.credential_requirements import upsert_binding
    from app.models.credential import Credential
    from app.models.marketplace import MarketplaceVersion
    from app.seed import default_marketplace_skills as seeds
    from app.services.execution_contract.identity import ContractError
    from app.skills.execution.skill_image_provider import _attached
    from app.skills.intake import catalog
    from tests.test_ad_installation import plan

    await setup(db, client, monkeypatch, tmp_path)
    run, actor, fence = await enabled_chat(db)
    engine = os.getenv("TEST_STUDIO_IMAGE", "sha256:" + "e" * 64)
    monkeypatch.setattr(settings, "document_studio_image", engine)
    if not os.getenv("SKILL_INSPECTOR_IMAGE"):
        monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "1" * 64)
        monkeypatch.setattr(scanner, "scan", safe)
    item = await seeds._seed_image_generation_skill(
        db, skill_dir=seeds._IMAGE_SKILL_DIR, storage_root=seeds._system_storage_root()
    )
    await db.commit()
    assert await catalog.inspect_next(db)
    await catalog.require_original(db, item.latest_version_id)
    source: dict[str, object] = {"item_id": str(item.id), "version_id": str(item.latest_version_id)}
    if reviewed:
        version = await db.get_one(MarketplaceVersion, item.latest_version_id)
        source["review"] = await plan(client, item, version)
    res = await client.post(
        ROOT + "/marketplace",
        headers=KEY,
        json=source,
    )
    assert res.status_code == 202, res.text
    url = ROOT + "/" + res.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view.get("decision") in {"allow", "confirm"}, view
    approval = {k: view[k] for k in ("report_digest", "decision_digest")}
    res = await client.post(url + "/commit", headers=KEY, json={**approval, "confirmed": True})
    assert res.status_code == 201, res.text
    skill = await db.get_one(Skill, UUID(res.json()["skill_id"]))
    db.add(AgentSkillLink(skill_id=skill.id, agent_id=run.agent_id))
    await db.commit()
    with pytest.raises(ContractError, match="connection_required"):
        await _attached(db, fence, run.agent_id)
    cred = Credential(
        id=uuid4(),
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        user_id=run.user_id,
        definition_key="openai_compatible",
        name="test",
    )
    await seal(cred, {"base_url": "https://image.example/v1", "api_key": "fixture-only"}, db=db)
    db.add(cred)
    await db.flush()
    await upsert_binding(
        db,
        skill=skill,
        context=fence.tenant,
        requirement_key="image_endpoint",
        credential_id=cred.id,
    )
    await db.commit()
    assert run.agent_id
    boundary = profiles.Boundary(actor.participant_id, "read", Pins(fence.tenant))
    _, proof = await profiles.inspect_link(db, fence, run.agent_id, skill.id, boundary)
    assert proof.connection_revisions == ((cred.id, cred.connection_revision),)
    assert proof.source_version == "0.4.2"
    assert await _attached(db, fence, run.agent_id) == (
        run.user_id,
        proof.connection_revisions[0],
        engine,
    )
    assert "fixture-only" not in str(proof.evidence())
    return run, actor, fence, skill, cred, proof, boundary


@pytest.mark.parametrize("reviewed", [False, True])
async def test_market_image_intake_and_account_pins(client, db, tmp_path, monkeypatch, reviewed):
    from app.authz.execution_access import Pins
    from app.services.execution_contract.identity import ContractError
    from app.skills.execution.skill_image_provider import _attached

    run, actor, fence, skill, cred, proof, boundary = await connected_image(
        client, db, tmp_path, monkeypatch, reviewed=reviewed
    )
    assert run.agent_id
    assert proof.proof
    expected = proof.proof
    pinned = Pins(fence.tenant, proof.connection_revisions)

    async def check(action, original):
        decision = await evidence.check_skill_access(
            db, actor.participant_id, action, pinned, skill.id, original, proof.execution_tree_hash
        )
        return decision.code

    assert await check("send", expected) == "allow"
    assert await check("resume", replace(expected, hold_state="grace")) == "stale"
    assert (
        await check("model", replace(expected, expires_at=expected.expires_at + timedelta(hours=1)))
        == "stale"
    )
    cred.name = "changed"
    await db.commit()
    _, changed = await profiles.inspect_link(db, fence, run.agent_id, skill.id, boundary)
    assert changed.connection_revisions != proof.connection_revisions
    assert await check("send", expected) == "stale"
    cred.status = "revoked"
    await db.commit()
    assert await check("publish", expected) == "denied"
    with pytest.raises(ContractError):
        await _attached(db, fence, run.agent_id)


async def test_parallel_inspections_before_plan_savepoints(client, db, tmp_path, monkeypatch):
    from app.approvals.tool_modes import ToolApprovalPlan
    from app.skills.execution.skill_approval import PrepareSkills

    _, fence, ctx, _, slug = await installed(client, db, tmp_path, monkeypatch)
    calls = [
        ToolCall(
            name="execute_in_skill",
            args={
                "command": "python scripts/clean.py",
                "skill_directory": f"/runtime/{ctx.thread_id}/skills/{slug}/",
            },
            id=key,
            type="tool_call",
        )
        for key in ["first", "second"]
    ]
    state = {"messages": [AIMessage(id="step", content="", tool_calls=calls)]}
    step = PrepareSkills([_create_skill_execute_tool(ctx)], ToolApprovalPlan(path="chat"), None)
    with run_fence_scope(fence):
        prepared = await step.evaluate(state)
        assert prepared and not prepared["messages"]
        assert set(prepared["skill_plans"]) == {"first", "second"}
        assert not await db.scalar(select(Effect))
