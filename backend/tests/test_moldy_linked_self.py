from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.authz.independent_job_execution import authorize_independent_job_execution
from app.chat_recovery.fence import run_fence_scope
from app.exceptions import AppError
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from tests.authz.d04_support import authz as authz
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, make_agent
from tests.test_moldy_delegations import ROUTE, review
from tests.test_moldy_proposals import TOOL, begin, finish, tools_for
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import HOME
from tests.test_moldy_sessions import configured as configured


async def authorize(db, job, run_id=None):
    return await authorize_independent_job_execution(
        db,
        run_id=run_id or job.child_run_id,
        conversation_id=job.child_conversation_id,
        context=unit_context(TEST_USER_ID),
    )


async def connect(db, client, main_run, configured):
    target = await make_agent(
        db, name="정원 조사원", model_id=configured, runtime_policy={"version": 1}
    )
    target.system_prompt = "ONLY_FOR_APPROVED_RESEARCHER"
    db.add(AgentMemorySettings(agent_id=target.id, memory_policy_override="off"))
    await db.commit()
    data = review(main_run, target.id)
    card = (await client.post(ROUTE, json=data)).json()
    assert card["action"] == "link"
    linked = await client.post(
        ROUTE,
        json={
            **data,
            "operation": "link",
            "request_id": str(uuid4()),
            "confirmation_id": card["confirmation_id"],
        },
    )
    assert linked.json()["action"] == "next_turn"
    return target


async def attach_defaults(db, client, main_run, tmp_path, monkeypatch):
    from app.config import settings
    from app.skills.intake import catalog, scanner
    from tests.skill_intake.test_workflow import run_job, safe
    from tests.test_moldy_sessions import SESSIONS, request
    from tests.test_template_skill_auto_install import _seed_marketplace

    await _seed_marketplace(db, tmp_path, monkeypatch)
    monkeypatch.setattr(scanner, "scan", safe)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    monkeypatch.setattr(settings, "skill_inspector_image", "sha256:" + "d" * 64)
    while await catalog.inspect_next(db):
        pass
    for attempt in range(2):
        res = await client.post(
            SESSIONS,
            json={
                **request(),
                "expected_generation": main_run["main"]["main_generation"],
                "intent": "prepare_documents",
            },
        )
        assert res.status_code == 200, res.text
        if attempt == 0:
            for _job in range(3):
                await run_job()
    home = (await client.get(HOME)).json()
    assert {r["format"]: r["state"] for r in home["document_skills"]} == {
        "docx": "linked",
        "xlsx": "linked",
        "pptx": "linked",
    }


@pytest.mark.parametrize("first", ["self", "delegate"])
async def test_linked_research_and_self_are_separate(
    db, client, main_run, configured, monkeypatch, first, tmp_path
):
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    await attach_defaults(db, client, main_run, tmp_path, monkeypatch)
    target = await connect(db, client, main_run, configured)
    run, _ = await begin(db, main_run, "안녕하세요")
    await finish(db, run)
    for _ in range(2):
        home = (await client.get(HOME)).json()
        assert home["delegation_instruction_ref"] == str(run.id)
        assert home["can_start_self_task"] and home["instruction_ref"] == str(run.id)
    jobs = {}
    views = {}
    for mode in [first, "self" if first == "delegate" else "delegate"]:
        arg = {"kind": mode}
        if mode == "delegate":
            arg["researcher"] = target.name
        text = (
            "정원 조사원에게 공개 자료 조사를 맡겨 주세요"
            if mode == "delegate"
            else "몰디가 직접 공개 자료를 심층 조사해 주세요"
        )
        run, fence = await begin(db, main_run, text)
        with run_fence_scope(fence):
            assert "confirmation_required" in await tools_for(run)[TOOL].ainvoke(arg)
        await finish(db, run)
        item = (await client.get(HOME)).json()["proposal"]
        assert item["kind"] == mode and item["source"] == str(run.id)
        body = {
            **main_run,
            "request_id": item["request_id"],
            "typed_args": {"format": "text", "instruction_ref": str(run.id)},
        }
        if mode == "delegate":
            assert (await client.post(WORK, json=body)).status_code == 409
            card = (
                await client.post(
                    ROUTE, json={**review(body, target.id), "request_id": item["request_id"]}
                )
            ).json()
            assert card["action"] == "delegate" and card["instruction"] == text
            body["typed_args"]["delegation"] = {
                "target_id": str(target.id),
                "confirmation_id": card["confirmation_id"],
            }
        started = await client.post(WORK, json=body)
        assert started.status_code == 201, started.text
        views[mode] = started.json()
        replay = await client.post(WORK, json=body)
        assert replay.status_code == 200 and replay.json() == views[mode]
        job = (
            await db.scalars(
                select(IndependentChatJob).filter_by(request_id=UUID(item["request_id"]))
            )
        ).one()
        jobs[mode] = job
        assert job.child_agent_id == (target.id if mode == "delegate" else run.agent_id)
        assert await authorize(db, job)
        await db.commit()
        actors = (
            await db.execute(
                select(ConversationRunAgent.role, ConversationRunAgent.agent_id_snapshot).filter_by(
                    run_id=job.child_run_id
                )
            )
        ).all()
        assert actors == [("root", job.child_agent_id)]
        if mode == "self":
            cfg = await isolated_preparation(db, job, tmp_path)
            assert cfg.access_plan and len(cfg.access_plan.skill_links) == 3
            await db.commit()
    assert len((await db.scalars(select(IndependentChatJob))).all()) == launch.await_count == 2
    assert jobs["self"].child_conversation_id != jobs["delegate"].child_conversation_id
    view = views[first]
    path = f"{WORK}/{view['work_id']}/actions"
    cancel = {
        "action_id": str(uuid4()),
        "action": "cancel",
        "expected_revision": 1,
        "step_id": view["steps"][0]["step_id"],
        "main": main_run["main"],
    }
    for _ in range(2):
        assert (await client.post(path, json=cancel)).status_code == 200
    with pytest.raises(AppError):
        await authorize(db, jobs[first])
    await db.commit()
    assert await authorize(db, jobs["self" if first == "delegate" else "delegate"])


async def isolated_preparation(db, job, tmp_path, run_id=None):
    from app.authz.conversation_run_scope import (
        RunConversationTarget,
        RunExecutionTarget,
        lock_executable_run,
    )
    from app.services.prepared_run_adapter import (
        PreparedRunRequest,
        PreparedRunResolver,
        chat_config_resolver,
    )
    from tests.conftest import override_get_current_user

    ctx = unit_context(TEST_USER_ID)
    target = RunExecutionTarget(
        run_id or job.child_run_id,
        RunConversationTarget(job.child_conversation_id, job.child_agent_id, ctx),
    )
    user = await override_get_current_user()
    resolver = PreparedRunResolver(
        PreparedRunRequest(ctx, chat_config_resolver(user, ctx), tmp_path)
    )
    assert await authorize(db, job, run_id)
    run = await lock_executable_run(db, target)
    assert run is not None
    prepared = await resolver(db, run)
    cfg = resolver.execution_cfg
    assert cfg and cfg.independent_job
    assert not prepared.subagents and not cfg.subagents_config and not cfg.async_subagents
    assert "ONLY_FOR_APPROVED_RESEARCHER" not in cfg.system_prompt
    assert cfg.access_plan and not cfg.access_plan.sub_agent_links
    assert prepared.independent_job
    assert not prepared.child_tools and not prepared.child_task_agents and not prepared.mcp_configs
    assert "ONLY_FOR_APPROVED_RESEARCHER" not in prepared.system_prompt
    assert not {t.name for t in prepared.tools} & {"task", "moldy_platform_read", TOOL}
    assert not any(key.startswith("child:") for key in prepared.versions)
    return cfg


async def test_resume_keeps_self_isolated_and_revoked_delegate_cannot_run(
    db, client, main_run, configured, monkeypatch, tmp_path
):
    from app.authz.agent_delegations import commit_and_apply
    from app.authz.runtime import runtime_authz
    from app.models.conversation_run import ConversationRun
    from app.schemas.agent import AgentUpdate
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.agent_query_service import get_agent
    from app.services.agent_update_service import update_agent
    from app.services.conversation_run_state import transition_run
    from app.services.tenants.versioning import etag
    from tests.sqlite_test_engine import TestSession
    from tests.test_moldy_delegations import followup

    ctx = unit_context(TEST_USER_ID)
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    target = await connect(db, client, main_run, configured)
    data = await followup(db, main_run)
    source = data["typed_args"]["instruction_ref"]
    endpoint = f"/api/conversations/{data['conversation_id']}/runs/{source}/independent-jobs"
    req = {
        "request_id": str(uuid4()),
        "target_id": str(target.id),
        "instruction": "연결만으로는 전송할 수 없음",
    }
    assert (await client.post(endpoint, json=req)).status_code == 404
    delegated = {
        **data,
        "request_id": str(uuid4()),
        "typed_args": {
            **data["typed_args"],
            "delegation": {"target_id": str(target.id), "confirmation_id": str(uuid4())},
        },
    }
    assert (await client.post(WORK, json=delegated)).status_code in (404, 409)
    assert not await db.scalar(select(IndependentChatJob.id))
    assert (await client.post(WORK, json=data)).status_code == 201
    own = (await db.scalars(select(IndependentChatJob))).one()
    nested = (
        f"/api/conversations/{own.child_conversation_id}/runs/{own.child_run_id}/independent-jobs"
    )
    assert (await client.post(nested, json=req)).status_code in (404, 409)
    card = (await client.post(ROUTE, json=review(data, target.id))).json()
    assert card["action"] == "delegate"
    delegated["typed_args"]["delegation"]["confirmation_id"] = card["confirmation_id"]
    response = await client.post(WORK, json=delegated)
    assert response.status_code == 201, response.text
    other = (await db.scalars(select(IndependentChatJob).filter_by(child_agent_id=target.id))).one()
    assert launch.await_count == 2
    child = await db.get_one(ConversationRun, own.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="moldy-eg-e-linked")
    await transition_run(db, child, "interrupted", interrupt_id="moldy-eg-e-interrupt")
    await db.commit()
    resumed = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=own.child_conversation_id,
            root_agent_id=own.child_agent_id,
            context=ctx,
            source="chat",
            run_source="resume",
            parent_run_id=child.id,
            interrupt_id="moldy-eg-e-interrupt",
            input_preview="resume",
        ),
    )
    assert [(p.role, p.agent_id_snapshot) for p in resumed.participants] == [
        ("root", own.child_agent_id)
    ]
    await db.commit()
    await isolated_preparation(db, own, tmp_path, run_id=resumed.run_id)
    await db.commit()
    async with TestSession() as editor:
        root = await get_agent(editor, own.parent_agent_id, ctx)
        assert root
        await update_agent(
            editor,
            root,
            AgentUpdate(sub_agent_ids=[], confirm_delegation=True),
            context=ctx,
            expected_version=etag(root.updated_at),
        )
        await commit_and_apply(editor, runtime_authz())
    with pytest.raises(AppError):
        await authorize(db, other)
    await db.commit()
    await isolated_preparation(db, own, tmp_path, run_id=resumed.run_id)
    assert len((await db.scalars(select(IndependentChatJob))).all()) == 2


async def test_linked_main_rechecks_run_permission_before_showing_the_source(
    db, client, main_run, configured, authz
):
    from app.models.conversation_run import ConversationRun
    from tests.authz.d04_support import allow
    from tests.test_moldy_delegations import followup

    target = await connect(db, client, main_run, configured)
    latest = await followup(db, main_run)
    ref = latest["typed_args"]["instruction_ref"]
    run = await db.get_one(ConversationRun, UUID(ref))
    root = ("can_run", f"agent:{run.agent_id}")
    base = allow(("can_use", f"llm_model:{configured}"))
    authz.use(base | allow(root))
    home = await client.get(HOME)
    assert home.status_code == 200, home.text
    assert home.json()["instruction_ref"] == ref and home.json()["can_start_self_task"]
    denied = await client.post(ROUTE, json=review(latest, target.id))
    assert denied.status_code in (403, 404)
    assert target.name not in denied.text
    authz.use(base)
    blocked = await client.get(HOME)
    assert blocked.status_code in (403, 404)
    assert ref not in blocked.text
    authz.use(base | allow(root))
    assert (await client.get(HOME)).json()["instruction_ref"] == ref
    assert not await db.scalar(select(IndependentChatJob.id))
