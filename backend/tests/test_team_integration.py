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
