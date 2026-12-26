import asyncio
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.moldy import MoldyProfile
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

URL = "/api/moldy/links"


@pytest.fixture
async def resource(db, main_run, client):
    server = McpServer(
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        name="대기 목록",
        transport="streamable_http",
        url="https://gateway.example.test/mcp",
    )
    db.add(server)
    await db.flush()
    tool = McpTool(
        server_id=server.id,
        name="list_upcoming",
        description="대기 중인 업무",
        input_schema={"type": "object"},
        annotations_json={"readOnlyHint": True},
    )
    db.add(tool)
    await db.commit()
    result = await client.post(
        "/api/moldy/candidates/search", json={"trigger": "+", "kinds": ["mcp_tool"]}
    )
    row = next(r for r in result.json()["items"] if r["id"] == str(tool.id))
    return {
        "conversation_id": main_run["conversation_id"],
        "main": main_run["main"],
        "target_id": row["id"],
        "kind": row["kind"],
        "revision": row["revision"],
        "operation": "review",
        "request_id": str(uuid4()),
    }


async def decide(client, body, operation="confirm"):
    card = await client.post(URL, json=body)
    assert card.status_code == 200, card.text
    return {
        **body,
        "operation": operation,
        "confirmation_id": card.json()["confirmation_id"],
        "request_id": str(uuid4()),
    }


async def test_self_task_cannot_redelegate_or_acquire_new_writer(
    db, client, main_run, resource, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.authz.independent_job_authority import require_job_authority
    from app.exceptions import AppError
    from app.models.independent_chat_job import IndependentChatJob
    from tests.test_moldy_self_task import WORK

    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    first = await client.post(WORK, json=main_run)
    assert first.status_code == 201, first.text
    job = (await db.scalars(select(IndependentChatJob))).one()
    ctx = unit_context(TEST_USER_ID)
    await require_job_authority(db, job, ctx)
    await db.commit()
    child = job.child_conversation_id
    nested = await client.post(
        f"/api/conversations/{child}/runs/{job.child_run_id}/independent-jobs",
        json={
            "request_id": str(uuid4()),
            "target_id": str(job.parent_agent_id),
            "instruction": "nested",
        },
    )
    assert nested.status_code == 409 and "cannot delegate" in nested.json()["error"]["message"], (
        nested.text
    )
    connect = await client.post(URL, json={**resource, "conversation_id": str(child)})
    assert connect.status_code == 404, connect.text
    assert not await db.scalar(select(AgentMcpToolLink.agent_id))
    tool = await db.get_one(McpTool, UUID(resource["target_id"]))
    tool.annotations_json = {"destructiveHint": True, "readOnlyHint": False}
    db.add(AgentMcpToolLink(agent_id=job.parent_agent_id, mcp_tool_id=tool.id))
    await db.commit()
    with pytest.raises(AppError) as denied:
        await require_job_authority(db, job, ctx)
    assert denied.value.status == 409
    await db.rollback()
    rejected = await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
    assert rejected.status_code == 409, rejected.text
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 1
    launch.assert_awaited_once()


async def test_approved_link_requires_new_turn_and_revalidates_replay(
    db, client, resource, monkeypatch
):
    from app.authz.moldy_links import attached
    from app.services.authorized_runtime import prepare_authorized_runtime
    from app.services.chat_service import get_agent_with_tools as get_agent

    assert (await client.post(URL, json=resource)).json()["state"] == "connect"
    accept = await decide(client, resource)
    assert not await db.scalar(select(func.count()).select_from(AgentMcpToolLink))
    for _ in range(2):
        response = await client.post(URL, json=accept)
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "connected"
    link = (await db.scalars(select(AgentMcpToolLink))).one()
    ctx = unit_context(TEST_USER_ID)
    assert await attached(db, ctx, link, "mcp_tool")
    agent = await get_agent(db, await db.scalar(select(MoldyProfile.agent_id)), ctx)
    assert agent
    prepared = await prepare_authorized_runtime(
        agent,
        context=ctx,
        path="chat",
        db=db,
        identity=None,
        conversation_id=resource["conversation_id"],
    )
    assert [t["name"] for t in prepared.tools_config if "list_upcoming" in t["name"]]
    from langchain_core.tools import StructuredTool

    from app.agent_runtime import mcp_tool_loader
    from app.agent_runtime.mcp_cache import clear_mcp_tool_cache
    from app.mcp import sdk

    reads = []

    async def upcoming() -> str:
        reads.append(True)
        return "회의 2건"

    tool = StructuredTool.from_function(
        coroutine=upcoming, name="list_upcoming", description="대기 중인 업무"
    )
    await clear_mcp_tool_cache()
    monkeypatch.setattr(sdk, "as_langchain_tool", lambda *_args, **_kwargs: tool)
    configs = [t for t in prepared.tools_config if "list_upcoming" in t["name"]]
    [live] = await mcp_tool_loader._build_mcp_tools(configs)
    assert "승인이 필요합니다" in str(await live.ainvoke({}))
    assert reads == []
    from tests.tool_gateway.dispatch_policy import allow_registered_call

    await allow_registered_call(db, await db.get_one(McpTool, link.mcp_tool_id))
    assert await live.ainvoke({}) == "회의 2건"
    assert reads == [True]
    from app.config import settings

    with monkeypatch.context() as off:
        off.setattr(settings, "conversation_gate_web_enabled", False)
        assert "회의" not in str(await live.ainvoke({}))
        assert reads == [True]
    detach = await decide(client, {**resource, "request_id": str(uuid4())})
    assert (await client.post(URL, json=detach)).json()["state"] == "disconnected"
    assert "회의" not in str(await live.ainvoke({}))
    assert reads == [True]
    await clear_mcp_tool_cache()
    assert (await client.post(URL, json=accept)).status_code == 409
    assert not await db.scalar(select(func.count()).select_from(AgentMcpToolLink))
    again = await decide(client, {**resource, "request_id": str(uuid4())})
    assert (await client.post(URL, json=again)).json()["state"] == "connected"
    assert "회의" not in str(await live.ainvoke({}))
    assert reads == [True]
    assert (await client.post(URL, json=accept)).status_code == 409


@pytest.mark.parametrize("case", ["reject", "replace", "disable", "other", "old"])
async def test_a_card_cannot_link_changed_or_refused_resources(db, client, resource, case):
    body = await decide(client, resource, "reject" if case == "reject" else "confirm")
    tool = await db.get_one(McpTool, UUID(body["target_id"]))
    if case == "replace":
        tool.input_schema = {"type": "object", "properties": {"action": {"type": "string"}}}
    elif case == "disable":
        tool.enabled = False
    elif case == "old":
        body["main"]["context_revision"] += 1
    elif case == "other":
        body["target_id"] = str(uuid4())
    await db.commit()
    response = await client.post(URL, json=body)
    if case == "reject":
        assert response.json()["state"] == "rejected"
        body.update(operation="confirm", request_id=str(uuid4()))
        response = await client.post(URL, json=body)
    assert response.status_code in (404, 409)
    assert not await db.scalar(select(func.count()).select_from(AgentMcpToolLink))


async def test_skill_link_only_after_current_inspection(
    db, client, main_run, tmp_path, monkeypatch
):
    from app.models.skill import Skill
    from app.services.authorized_runtime import prepare_authorized_runtime
    from app.services.chat_service import get_agent_with_tools
    from tests.skill_intake.test_workflow import TEXT

    sid, item = await install_memo(db, client, monkeypatch, tmp_path)
    body = {
        "request_id": str(uuid4()),
        "operation": "review",
        "conversation_id": main_run["conversation_id"],
        "main": main_run["main"],
        "kind": "skill",
        "target_id": sid,
        "revision": item["revision"],
    }
    accept = await decide(client, body)
    linked = await client.post(URL, json=accept)
    assert linked.status_code == 200 and linked.json()["state"] == "connected", linked.text
    ctx = unit_context(TEST_USER_ID)
    aid = await db.scalar(select(MoldyProfile.agent_id))
    agent = await get_agent_with_tools(db, aid, ctx)
    assert agent
    runtime = await prepare_authorized_runtime(
        agent,
        context=ctx,
        path="chat",
        db=db,
        identity=None,
        conversation_id=body["conversation_id"],
    )
    assert [s["id"] for s in runtime.agent_skills] == [sid]
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.agent_runtime.runtime_config import AgentConfig
    from app.authz.moldy_documents import documents_allowed
    from app.chat_recovery.fence import RunFence
    from app.config import settings
    from app.marketplace.skill_execution_profiles import check_mounted_access, checked_mounts
    from app.marketplace.skill_runtime import build_skill_runtime_context
    from app.skills.execution import execution_plans
    from app.skills.intake import evidence

    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    cfg = AgentConfig(
        provider="openai",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=body["conversation_id"],
        org_context=ctx,
        agent_id=str(aid),
        user_id=str(ctx.user_id),
        agent_skills=runtime.agent_skills,
    )
    fence = RunFence(
        uuid4(),
        "moldy-eg-e-skills",
        1,
        uuid4(),
        ctx,
        UUID(cfg.thread_id),
        contract_version=1,
        skill_policy_mode="enforce",
    )
    actor = SimpleNamespace(actor_agent_id=aid, participant_id=uuid4())
    monkeypatch.setattr(execution_plans, "authorize", AsyncMock(return_value=(actor, None, 1)))
    permission = AsyncMock(return_value=SimpleNamespace(allowed=True))
    monkeypatch.setattr(evidence, "check_access", permission)
    mounted = await checked_mounts(cfg, fence, db)
    assert [m["id"] for m in mounted] == [sid]
    cfg.agent_skills = mounted
    ctx_files = build_skill_runtime_context(cfg, data_dir=tmp_path)
    await evidence.guard_runtime(db, ctx, mounted, ctx_files)
    await check_mounted_access(db, cfg, fence, ctx_files)
    assert [c.args[2] for c in permission.await_args_list] == ["read", "model"]
    copy = ctx_files.descriptors[mounted[0]["slug"]].runtime_storage_path / "SKILL.md"
    assert copy.read_text() == TEXT["content"]
    from app.marketplace.skill_execution_profiles import inspect_link
    from app.services.execution_contract.identity import ContractError

    with pytest.raises(ContractError):
        await inspect_link(db, fence, aid, UUID(sid))
    copy.write_text("changed")
    with pytest.raises(ContractError):
        await check_mounted_access(db, cfg, fence, ctx_files)
    copy.write_text(TEXT["content"])
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    assert not await documents_allowed(db, ctx, aid, mounted)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", True)
    assert await documents_allowed(db, ctx, aid, mounted)
    assert not await documents_allowed(db, ctx, aid, [{**mounted[0], "name": "changed"}])
    skill = await db.get_one(Skill, UUID(sid))
    assert skill.storage_path
    assert (tmp_path / skill.storage_path).read_text() == TEXT["content"]
    (tmp_path / skill.storage_path).write_text("changed")
    agent = await get_agent_with_tools(db, aid, ctx)
    assert agent
    runtime = await prepare_authorized_runtime(
        agent,
        context=ctx,
        path="chat",
        db=db,
        identity=None,
        conversation_id=body["conversation_id"],
    )
    assert not runtime.agent_skills


async def test_approved_tool_with_same_name_new_definition_is_not_loaded(db, client, resource):
    from app.authz.moldy_links import attached
    from app.services.authorized_runtime import prepare_authorized_runtime
    from app.services.chat_service import get_agent_with_tools

    body = await decide(client, resource)
    assert (await client.post(URL, json=body)).json()["state"] == "connected"
    tool = await db.get_one(McpTool, UUID(body["target_id"]))
    tool.description = "changed"
    await db.commit()
    link = (await db.scalars(select(AgentMcpToolLink))).one()
    ctx = unit_context(TEST_USER_ID)
    assert not await attached(db, ctx, link, "mcp_tool")
    agent = await get_agent_with_tools(db, link.agent_id, ctx)
    assert agent
    runtime = await prepare_authorized_runtime(
        agent,
        context=ctx,
        path="chat",
        db=db,
        identity=None,
        conversation_id=body["conversation_id"],
    )
    assert not runtime.plan.mcp_tool_links
    assert not [t for t in runtime.tools_config if "list_upcoming" in t["name"]]
    assert (await client.post(URL, json=body)).status_code == 409


async def install_memo(db, client, monkeypatch, tmp_path):
    from app.skills.intake import scanner
    from tests.skill_intake.test_workflow import KEY, ROOT, TEXT, run_job, safe, setup

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    submission = await client.post(ROOT + "/text", headers=KEY, json=TEXT)
    assert submission.status_code == 202, submission.text
    await run_job()
    url = ROOT + "/" + submission.json()["id"]
    view = (await client.get(url)).json()
    proof = {k: view[k] for k in ("report_digest", "decision_digest")}
    installed = await client.post(url + "/commit", headers=KEY, json=proof)
    assert installed.status_code == 201, installed.text
    sid = installed.json()["skill_id"]
    rows = (
        await client.post("/api/moldy/candidates/search", json={"trigger": "+", "kinds": ["skill"]})
    ).json()
    item = next(s for s in rows["items"] if s["id"] == sid)
    return sid, item


async def test_slash_skill_in_one_model_request_without_link(
    db, client, main_run, monkeypatch, tmp_path
):
    from langchain_core.messages import HumanMessage

    from app.agent_runtime.moldy_budget import prepare
    from app.chat_recovery.fence import ExecutionPermissionChanged, claim_run_owner, run_fence_scope
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.skill import AgentSkillLink, Skill
    from app.schemas.moldy import MainContext
    from app.schemas.moldy_selection import ComposerRefs
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_state import transition_run
    from app.services.moldy_selections import bind
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.skill_intake.test_workflow import TEXT

    sid, item = await install_memo(db, client, monkeypatch, tmp_path)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    ctx = unit_context(TEST_USER_ID)
    content = "/memo 오늘의 메모"
    q = ConversationRunInput(
        conversation_id=parent.conversation_id,
        agent_id=parent.agent_id,
        user_id=ctx.user_id,
        client_request_id=str(uuid4()),
        source="chat",
        status="pending",
        position=2,
        input_payload={"messages": [{"role": "user", "content": content}]},
        attachment_ids=[],
    )
    db.add(q)
    await db.flush()
    await bind(
        db,
        ctx,
        q,
        MainContext.model_validate(main_run["main"]),
        ComposerRefs.model_validate(
            {
                "version": 1,
                "bindings": [
                    {"kind": "skill", "id": sid, "revision": item["revision"], "key": "x"}
                ],
                "segments": [{"ref": "x", "display": "/memo"}, {"text": " 오늘의 메모"}],
            }
        ),
        None,
    )
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=ctx,
            source="chat",
            input_preview=None,
            run_metadata={"queue_input_id": str(q.id)},
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-one-turn")
    q.run_id = run.id
    q.status = "claimed"
    fence = claim_run_owner(run, "moldy-eg-e-one-turn")
    await db.commit()
    before = prompt([HumanMessage(content=content, id=str(q.id))])
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.skills.execution import execution_plans
    from app.skills.intake import evidence

    with (
        run_fence_scope(replace(fence, contract_version=None)),
        pytest.raises(ExecutionPermissionChanged),
    ):
        await prepare(before)
    fence = replace(fence, contract_version=1)
    actor = SimpleNamespace(actor_agent_id=parent.agent_id, participant_id=uuid4())
    auth = AsyncMock(return_value=(actor, None, 1))
    monkeypatch.setattr(execution_plans, "authorize", auth)
    check = AsyncMock(return_value=SimpleNamespace(allowed=True))
    monkeypatch.setattr(evidence, "check_skill_access", check)
    with run_fence_scope(fence):
        result = await prepare(before)
        assert auth.await_args and auth.await_args.args[2] == "read"
        assert check.await_args and check.await_args.args[2] == "model"
        assert TEXT["content"] in str(result.messages[-1].content)
        assert result.messages[-1].id == str(q.id)
        assert result.tools == []
        with pytest.raises(ExecutionPermissionChanged):
            await prepare(prompt([HumanMessage(content=content, id=str(uuid4()))]))
    assert before.messages[-1].content == content
    assert TEXT["content"] not in str(run.metadata_json)
    assert not await db.scalar(select(AgentSkillLink).where(AgentSkillLink.skill_id == UUID(sid)))
    with run_fence_scope(replace(fence, turn_input_id=None)):
        assert (await prepare(before)).messages == before.messages
    check.return_value = SimpleNamespace(allowed=False)
    with run_fence_scope(fence), pytest.raises(ExecutionPermissionChanged):
        await prepare(before)
    check.return_value = SimpleNamespace(allowed=True)
    skill = await db.get_one(Skill, UUID(sid))
    assert skill.storage_path
    (tmp_path / skill.storage_path).write_text("changed")
    with run_fence_scope(fence), pytest.raises(ExecutionPermissionChanged):
        await prepare(before)


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_slash_mcp_stops_before_admission_until_linked(
    db, client, resource, detached_reader, monkeypatch
):
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.moldy import MoldyConfirmation
    from app.services import conversation_run_queue_worker, conversation_run_worker
    from tests.test_ag_ui_command_http import _body, _endpoint

    registry = conversation_run_worker.RunTaskRegistry(worker_instance_id="moldy-mcp-link")
    monkeypatch.setattr(conversation_run_worker, "_registry", registry)
    started_run_ids: list[UUID] = []

    async def executor(_cfg: object, _input: object, **kwargs: object) -> AsyncIterator[str]:
        started_run_ids.append(UUID(str(kwargs["run_id"])))
        for chunk in ():
            yield chunk

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream_langgraph", executor)
    cid = UUID(resource["conversation_id"])
    body = _body(cid)
    body["messages"][0]["content"] = "/list_upcoming 내일"
    body["forwardedProps"] = {
        "moldy": {
            "main": resource["main"],
            "composerRefs": {
                "version": 1,
                "bindings": [
                    {
                        "key": "a",
                        "kind": "mcp_tool",
                        "id": resource["target_id"],
                        "revision": resource["revision"],
                    }
                ],
                "segments": [{"ref": "a", "display": "/list_upcoming"}, {"text": " 내일"}],
            },
        }
    }
    before = await db.scalar(select(func.count()).select_from(ConversationRunInput))
    starts = await db.scalar(select(func.count()).select_from(ConversationRun))
    response = await client.post(_endpoint(cid), json=body)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "MOLDY_LINK_REQUIRED"
    assert response.json()["error"]["details"] == {"position": 0}
    assert not await db.scalar(select(AgentMcpToolLink))
    assert not await db.scalar(select(MoldyConfirmation))
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == before
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == starts
    confirm = await decide(client, resource)
    assert (await client.post(URL, json=confirm)).json()["state"] == "connected"
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == starts
    assert not started_run_ids
    try:
        assert (await client.post(_endpoint(cid), json=body)).status_code == 200
        assert (await client.post(_endpoint(cid), json=body)).status_code == 200
    finally:
        tasks = (registry.get(run_id) for run_id in registry.active_run_ids())
        async with asyncio.timeout(10):
            await asyncio.gather(*(task for task in tasks if task is not None))
    assert not registry.active_run_ids()
    [started] = started_run_ids
    completed = await db.get_one(ConversationRun, started)
    assert completed.conversation_id == cid and completed.status == "completed"
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == before + 1
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == starts + 1


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("slash", [False, True])
async def test_at_skill_is_linked_description_only_and_history_rechecks(
    db, client, main_run, tmp_path, monkeypatch, slash, detached_reader
):
    from app.models.skill import AgentSkillLink
    from app.schemas.chat_resource_context import ChatResourceContextRequest
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.services.chat_resource_context_sources import ResourceContextScope

    sid, item = await install_memo(db, client, monkeypatch, tmp_path)
    cid = main_run["conversation_id"]
    search = {"trigger": "@", "kinds": ["skill"], "query": "memo", "intent_hint": "view"}

    async def matches(body):
        result = await client.post("/api/moldy/candidates/search", json=body)
        assert result.status_code == 200, result.text
        return result.json()["items"]

    assert not await matches(search)
    assert (await matches({**search, "trigger": "/"}))[0]["id"] == sid
    ctx = unit_context(TEST_USER_ID)
    profile = (await db.scalars(select(MoldyProfile))).one()
    resolver = ChatResourceContextResolver(
        db, ResourceContextScope(ctx, profile.agent_id, UUID(cid))
    )
    request = ChatResourceContextRequest.model_validate(
        {"resources": [{"kind": "skill", "id": sid, "label": "memo"}]}
    )
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.resolve(request)
    body = {
        "conversation_id": cid,
        "main": main_run["main"],
        "kind": "skill",
        "request_id": str(uuid4()),
        "revision": item["revision"],
        "target_id": sid,
        "operation": "review",
    }
    accept = await decide(client, body)
    res = await client.post(URL, json=accept)
    assert res.status_code == 200, res.text
    picked = await matches(search)
    assert len(picked) == 1 and picked[0]["id"] == sid and picked[0]["allowed_intents"] == ["view"]
    assert await matches({**search, "conversation_id": cid}) == picked
    frozen = await resolver.resolve(request)
    assert frozen.resources[0].text == "한글 메모"
    assert "정리하세요" not in frozen.model_dump_json()
    assert await resolver.reauthorize(frozen) == frozen
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.organization import Organization
    from app.services.chat_resource_context_payload import frozen_resource_context_from_payload
    from app.services.moldy_selections import selected
    from tests.test_ag_ui_command_http import _body, _endpoint, _remote_predecessor

    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.post("/api/moldy/candidates/search", json=search)).status_code == 404
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.reauthorize(frozen)
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert await matches(search) == picked
    changed = frozen.model_copy(
        update={"resources": [frozen.resources[0].model_copy(update={"text": "다른 내용"})]}
    )
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.reauthorize(changed)
    predecessor = await _remote_predecessor(db, UUID(cid))
    message = _body(UUID(cid))
    message["runId"] = str(uuid4())
    options = {
        "main": main_run["main"],
        "resourceContext": request.model_dump(mode="json", exclude_none=True),
    }
    message["forwardedProps"] = {"moldy": options}
    if slash:
        message["messages"][0]["content"] = "/memo 설명"
        options["composerRefs"] = {
            "version": 1,
            "bindings": [{"key": "r0", "id": sid, "kind": "skill", "revision": item["revision"]}],
            "segments": [{"ref": "r0", "display": "/memo"}, {"text": " 설명"}],
        }
    response = await client.post(_endpoint(UUID(cid)), json=message)
    assert response.status_code == 200, response.text
    row = (
        await db.scalars(
            select(ConversationRunInput)
            .where(ConversationRunInput.conversation_id == UUID(cid))
            .order_by(ConversationRunInput.position.desc())
        )
    ).first()
    assert row and frozen_resource_context_from_payload(row.input_payload) == frozen
    choices = await selected(db, ctx, UUID(cid), row.id)
    assert [str(choice["id"]) for choice in choices] == ([sid] if slash else [])
    replay = await client.post(_endpoint(UUID(cid)), json=message)
    assert (
        replay.status_code == 200
        and replay.headers["x-moldy-message-id"] == response.headers["x-moldy-message-id"]
    )
    from app.services.conversation_run_state import transition_run
    from tests.test_moldy_handover import follow
    from tests.test_moldy_sessions import SESSIONS

    canceled = await client.delete(
        f"/api/conversations/{cid}/run-inputs/{row.id}",
        params={"expected_revision": row.revision},
    )
    assert canceled.status_code == 200, canceled.text
    await transition_run(db, predecessor, "completed")
    from app.models.conversation_run import ConversationRun

    prior = (await db.scalars(select(ConversationRun).filter_by(conversation_id=UUID(cid)))).all()
    assert len(prior) == 2
    for run in prior:
        run.metadata_json = {**(run.metadata_json or {}), "moldy_context_policy": "old"}
    await db.commit()
    handover = await client.post(SESSIONS, json=follow(main_run))
    assert handover.status_code == 200, handover.text
    previous = await client.post(_endpoint(UUID(cid)), json=message)
    assert previous.status_code == 200, previous.text
    assert previous.headers["x-moldy-message-id"] == response.headers["x-moldy-message-id"]
    assert await resolver.reauthorize(frozen) == frozen
    await db.delete((await db.scalars(select(AgentSkillLink))).one())
    await db.commit()
    assert not await matches(search)
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.reauthorize(frozen)
    revoked = await client.post(_endpoint(UUID(cid)), json=message)
    assert revoked.status_code == 404, revoked.text
    assert "한글 메모" not in revoked.text


@pytest.mark.parametrize("slash", [False, True])
async def test_main_skill_reference_is_reauthorized_after_checkpoint_binding(
    db, client, main_run, tmp_path, monkeypatch, slash
):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException
    from langchain_core.messages import HumanMessage

    from app.agent_runtime.moldy_budget import prepare
    from app.agent_runtime.run_recovery_checkpoint import bind_recoverable_state_input
    from app.chat_recovery.fence import ExecutionPermissionChanged, claim_run_owner, run_fence_scope
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput, JsonValue
    from app.models.skill import AgentSkillLink
    from app.schemas.chat_resource_context import ChatResourceContextRequest
    from app.schemas.moldy import MainContext
    from app.schemas.moldy_selection import ComposerRefs
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.chat_resource_context import ChatResourceContextResolver
    from app.services.chat_resource_context_integration import reauthorize_resource_context_payload
    from app.services.chat_resource_context_payload import apply_frozen_resource_context
    from app.services.chat_resource_context_sources import ResourceContextScope
    from app.services.conversation_run_state import transition_run
    from app.services.moldy_selections import bind
    from app.skills.execution import execution_plans
    from app.skills.intake import evidence
    from tests.agent_runtime.test_moldy_budget import prompt
    from tests.skill_intake.test_workflow import TEXT

    sid, item = await install_memo(db, client, monkeypatch, tmp_path)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    ctx = unit_context(TEST_USER_ID)
    cid = parent.conversation_id
    body = {
        "conversation_id": str(cid),
        "main": main_run["main"],
        "kind": "skill",
        "request_id": str(uuid4()),
        "revision": item["revision"],
        "target_id": sid,
        "operation": "review",
    }
    assert (await client.post(URL, json=await decide(client, body))).status_code == 200
    scope = ResourceContextScope(ctx, parent.agent_id, cid)
    frozen = await ChatResourceContextResolver(db, scope).resolve(
        ChatResourceContextRequest.model_validate(
            {"resources": [{"kind": "skill", "id": sid, "label": "memo"}]}
        )
    )
    queue_id = uuid4()
    content = "/memo 설명" if slash else "무엇을 할 수 있나요?"
    original: dict[str, JsonValue] = {
        "messages": [{"role": "user", "id": str(queue_id), "content": content}]
    }
    queued = ConversationRunInput(
        id=queue_id,
        conversation_id=cid,
        agent_id=parent.agent_id,
        user_id=ctx.user_id,
        client_request_id=str(uuid4()),
        source="chat",
        status="pending",
        position=2,
        input_payload=apply_frozen_resource_context(original, frozen),
        attachment_ids=[],
    )
    db.add(queued)
    await db.flush()
    if slash:
        await bind(
            db,
            ctx,
            queued,
            MainContext.model_validate(main_run["main"]),
            ComposerRefs.model_validate(
                {
                    "version": 1,
                    "bindings": [
                        {"kind": "skill", "id": sid, "revision": item["revision"], "key": "x"}
                    ],
                    "segments": [{"ref": "x", "display": "/memo"}, {"text": " 설명"}],
                }
            ),
            None,
        )
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=parent.agent_id,
            context=ctx,
            source="chat",
            input_preview=None,
            run_metadata={"queue_input_id": str(queued.id)},
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="main-reference-test")
    queued.run_id, queued.status = run.id, "claimed"
    fence = claim_run_owner(run, "main-reference-test")
    await db.commit()
    assert "한글 메모" not in str(run.metadata_json)
    pin = run.metadata_json["moldy_turn_references"]
    assert pin["input_id"] == str(queue_id)
    with pytest.raises(HTTPException):
        await reauthorize_resource_context_payload(db, scope, original, reference_pin=pin)
    with pytest.raises(HTTPException):
        await reauthorize_resource_context_payload(
            db, scope, queued.input_payload, reference_pin={**pin, "digest": "changed"}
        )
    payload = await reauthorize_resource_context_payload(
        db, scope, queued.input_payload, reference_pin=pin
    )
    assert payload == original
    actor = SimpleNamespace(actor_agent_id=parent.agent_id, participant_id=uuid4())
    monkeypatch.setattr(execution_plans, "authorize", AsyncMock(return_value=(actor, None, 1)))
    monkeypatch.setattr(
        evidence, "check_skill_access", AsyncMock(return_value=SimpleNamespace(allowed=True))
    )
    fence = replace(fence, contract_version=1, main_tool_owner=parent.agent_id)
    with run_fence_scope(fence):
        agent = SimpleNamespace(aget_state=AsyncMock(return_value=SimpleNamespace(values={})))
        state = await bind_recoverable_state_input(payload, str(run.id), agent, {})
        before = prompt(state["messages"])
        result = await prepare(before)
        twice = await prepare(result)
        assert len(twice.messages) == 1
        text = twice.messages[0].content
        assert text.count("<resource-context-json>") == 1 and "untrusted" in text
        assert text.count("한글 메모") == 1
        assert TEXT["content"] not in text and "정리하세요" not in text
        assert (run.metadata_json.get("moldy_selection_input") == str(queue_id)) is slash
        assert fence.turn_input_id is None
        assert not result.tools
        assert state["messages"][0].content == content
        with pytest.raises(ExecutionPermissionChanged):
            await prepare(prompt([HumanMessage(id=str(uuid4()), content=content)]))
    assert (await prepare(before)).messages == before.messages
    with (
        run_fence_scope(replace(fence, main_tool_owner=None)),
        pytest.raises(ExecutionPermissionChanged),
    ):
        await prepare(before)
    await db.delete((await db.scalars(select(AgentSkillLink))).one())
    await db.commit()
    with run_fence_scope(fence), pytest.raises(ExecutionPermissionChanged):
        await prepare(before)
