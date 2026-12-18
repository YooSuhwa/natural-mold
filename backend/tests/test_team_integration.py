from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models.execution_contract import Continuation, ExecutionRequest
from app.services.execution_contract.admission import consume, wait_for
from app.services.execution_contract.chat import _resume, continuing_connection
from app.services.execution_contract.identity import ContractError
from app.team.parking import permitted_parent
from tests.execution_contract.test_effects import owned


@pytest.mark.parametrize("kind", ["approval", "team_reply"])
async def test_same_decision_cannot_consume_another_wait_or_resume_twice(db, kind):
    run, actor, _ = await owned(db)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    request.state = "waiting"
    await wait_for(db, request, kind, str(uuid4()), "same", run.id)
    await db.flush()
    other = await db.scalar(select(Continuation).filter_by(request_id=request.request_id))
    token = permitted_parent.set(run.id if kind == "team_reply" else None)
    try:
        event = await _resume(db, request, run.id, "same")
        assert event.kind == kind
        with pytest.raises(ContractError, match="stale"):
            await consume(db, request, event, uuid4())
        assert request.state == "waiting" and other.consumed_at is None
        await wait_for(db, request, kind, str(run.id), "same", run.id)
        await db.flush()
        successor = uuid4()
        assert await consume(db, request, event, successor) == successor
        assert await consume(db, request, event, uuid4()) == successor
        assert other.consumed_at is None and request.state == "running"
    finally:
        permitted_parent.reset(token)


async def test_team_event_and_connection_claim_are_mutually_exclusive(db):
    run, actor, _ = await owned(db)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    token = permitted_parent.set(run.id)
    try:
        with continuing_connection(uuid4(), uuid4()), pytest.raises(ContractError, match="stale"):
            await _resume(db, request, run.id, "reply")
        with pytest.raises(ContractError, match="stale"):
            await _resume(db, request, uuid4(), "reply")
    finally:
        permitted_parent.reset(token)


@pytest.mark.parametrize("change", [None, "hold", "detach", "delegator", "binding"])
async def test_marketplace_skill_revocation_blocks_delegated_reply(
    db, client, tmp_path, monkeypatch, change
):
    from dataclasses import replace
    from uuid import UUID

    from app.authz.execution_pins import credential_pins
    from app.chat_recovery.identity import recovery_runtime_digest
    from app.models.skill import AgentSkillLink, Skill
    from app.models.skill_intake import SkillInstallation
    from app.services import chat_service
    from app.services.authorized_runtime import prepare_authorized_runtime
    from app.skills.intake import scanner
    from app.team.messages import send
    from tests.agent_runtime.test_chat_recovery_identity import _config
    from tests.skill_intake.test_workflow import KEY, ROOT, run_job, safe, setup
    from tests.test_marketplace_install import _make_published_skill_item
    from tests.test_team_messages import members

    await setup(db, client, monkeypatch, tmp_path)
    monkeypatch.setattr(scanner, "scan", safe)
    item, version = await _make_published_skill_item(
        db, storage_path=tmp_path / "marketplace-versions" / "v1"
    )
    await db.commit()
    result = await client.post(
        ROOT + "/marketplace",
        headers=KEY,
        json={"item_id": str(item.id), "version_id": str(version.id)},
    )
    assert result.status_code == 202, result.text
    url = ROOT + "/" + result.json()["id"]
    await run_job()
    view = (await client.get(url)).json()
    assert view["state"] == "ready", view
    result = await client.post(
        url + "/commit",
        headers=KEY,
        json={k: view[k] for k in ("report_digest", "decision_digest")},
    )
    assert result.status_code == 201, result.text
    skill = await db.get_one(Skill, UUID(result.json()["skill_id"]))
    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    link = AgentSkillLink(agent_id=run.agent_id, skill_id=skill.id)
    db.add(link)
    await db.commit()
    assert run.agent_id
    agent = await chat_service.get_run_agent_with_tools(db, run.agent_id, fence.tenant)
    assert agent
    runtime = await prepare_authorized_runtime(
        agent, context=fence.tenant, path="chat", db=db, identity=None
    )
    (descriptor,) = runtime.agent_skills
    assert descriptor["inspection"]["installation"][1] == version.version_label
    assert descriptor["source_version_id"] == str(version.id)
    cfg = replace(
        _config(),
        org_context=fence.tenant,
        user_id=str(fence.tenant.user_id),
        agent_id=str(run.agent_id),
        access_plan=runtime.plan,
        agent_skills=runtime.agent_skills,
    )
    assert recovery_runtime_digest(cfg, version=2)
    assert not recovery_runtime_digest(
        replace(cfg, agent_skills=[{**descriptor, "inspection": None}]), version=2
    )
    pins = credential_pins(replace(cfg, tools_config=[], resolved_model_credential_id=None))
    assert len(pins) == 1
    root, child = await members(db, run, actor, fence, 1, pins, child_credentials=())
    question = await send(db, child, "ask", "question", "확인해 주세요", to=root.task_id)
    await db.commit()
    if change is None:
        response = await send(db, root, "answer", "reply", "원문", question_id=question.id)
        await db.commit()
        replay = await send(db, root, "answer", "reply", "원문", question_id=question.id)
        assert response.id == replay.id and replay.recipient_id == child.task_id
        return
    if change == "hold":
        installation = await db.get_one(SkillInstallation, UUID(result.json()["installation_id"]))
        installation.hold_state = "held"
    elif change == "detach":
        link.link_status = "broken"
    elif change == "delegator":
        link.delegated_by = fence.tenant.user_id
    else:
        link.config = {"credential_bindings": {"account": str(uuid4())}}
    await db.commit()
    with pytest.raises(ContractError):
        await send(db, root, "answer", "reply", "원문", question_id=question.id)


async def test_skill_upload_is_not_a_chat_resource_for_delegation(
    db, client, tmp_path, monkeypatch
):
    from uuid import UUID

    from app.models.conversation import Conversation
    from app.models.message_attachment import MessageAttachment
    from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
    from app.services.chat_resource_context import ChatResourceContextResolver, ResourceContextScope
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from app.skills.intake import workflow
    from tests.skill_intake.test_sources import prepare
    from tests.skill_intake.test_workflow import KEY, ROOT, TEXT
    from tests.test_team_messages import setup

    await prepare(db, client, monkeypatch, tmp_path)
    root, child = await setup(db, count=1)
    conv = await db.get_one(Conversation, root.fence.conversation_id)
    response = await client.post(
        ROOT + "/attachment-files",
        headers=KEY,
        params={"conversation_id": str(conv.id)},
        files={"file": ("private.skill", workflow.pack([("SKILL.md", TEXT["content"].encode())]))},
    )
    assert response.status_code == 201, response.text
    key = UUID(response.json()["upload_id"])
    assert not await db.get(MessageAttachment, key)
    scope = ResourceContextScope(child.fence.tenant, conv.agent_id, conv.id)
    with pytest.raises(ResourceContextNotFoundError):
        await ChatResourceContextResolver(db, scope).resolve(
            ChatResourceContextRequest(resources=[ChatResourceReference(kind="file", id=key)])
        )


@pytest.mark.parametrize(
    "change", [None, "connection", "twice", "wait", "revision", "approval", "timezone", "canceled"]
)
async def test_existing_team_follows_only_its_consumed_continuation(db, change):
    from types import SimpleNamespace

    from app.authz.execution_access import Pins
    from app.models.execution_contract import Participant
    from app.models.tool_connection_wait import ToolConnectionWait
    from app.services.execution_contract.admission import transition
    from app.team.access import join
    from tests.execution_contract.test_skill_plans import resume_worker
    from tests.test_team_messages import members

    run, actor, fence = await owned(db)
    run.run_source = "CHAT"
    run.metadata_json = {
        "skill_policy_mode": "enforce",
        "search_version": 2,
        "basic_tools_v2": [str(actor.request_id), "2026-12-17", "Asia/Seoul", True],
    }
    root, _ = await members(db, run, actor, fence, 1)
    run.interrupt_id = "approval"
    resumed, current = await resume_worker(
        db, run, SimpleNamespace(), actor_id=actor.participant_id
    )
    resumed.interrupt_id = run.interrupt_id
    resumed.recovery_runtime_digest = "b" * 64
    await transition(db, run)
    req = await db.get_one(ExecutionRequest, actor.request_id)
    if change in {"connection", "wait"}:
        token = uuid4()
        wait = ToolConnectionWait(
            tenant_id=run.tenant_id,
            org_id=run.org_id,
            user_id=run.user_id,
            conversation_id=run.conversation_id,
            agent_id=run.agent_id,
            target_kind="checkpoint",
            source_run_id=run.id,
            status="continuing",
            lease_token=token,
            slots=[{"interrupt_id": "approval"}],
        )
        db.add(wait)
        await db.flush()
        with continuing_connection(wait.id, token):
            event = await _resume(db, req, run.id, "approval")
        wait.status = "released"
        wait.continuation = "resumed"
        wait.continuation_run_id = resumed.id if change == "connection" else None
        wait.lease_token = None
    else:
        event = await _resume(db, req, run.id, "approval")
    await consume(db, req, event, resumed.id)
    if change == "twice":
        previous = resumed
        previous.interrupt_id = "second"
        resumed, current = await resume_worker(db, previous, SimpleNamespace())
        resumed.interrupt_id = "second"
        resumed.recovery_runtime_digest = "c" * 64
        await transition(db, previous)
        event = await _resume(db, req, previous.id, "second")
        await consume(db, req, event, resumed.id)
    if change == "revision":
        req.revision += 1
    elif change == "approval":
        resumed.interrupt_id = "other"
    elif change == "timezone":
        resumed.metadata_json = {
            **(resumed.metadata_json or {}),
            "basic_tools_v2": [str(actor.request_id), "2026-12-17", "UTC", True],
        }
    elif change == "canceled":
        from datetime import UTC, datetime

        run.cancel_requested_at = datetime.now(UTC)
    await db.commit()
    parent = (
        await db.scalars(select(Participant).filter_by(run_id=resumed.id, parent_path_id=None))
    ).one()

    async def attach():
        return await join(
            db, current, parent.participant_id, delegation=None, pins=Pins(fence.tenant)
        )

    if change in (None, "connection", "twice"):
        from app.team.runtime import runtime_session

        inbox = await runtime_session(db, current)
        assert inbox and inbox.task_id == root.task_id
        task = await attach()
        assert task.id == root.task_id and task.participant_id == parent.participant_id
        assert (await attach()).id == task.id
    else:
        with pytest.raises(ContractError):
            await attach()
