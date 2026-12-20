from uuid import uuid4

from sqlalchemy import func, select

from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.models.moldy import MoldyStep, MoldyWork
from app.models.organization import Organization
from app.schemas.builder import BuilderStatus
from app.services.builder_agent_finalization import confirm_build
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_briefings import account as account
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

HOME = "/api/moldy/home"
BUILDS = "/api/moldy/builds"


def draft(main_run):
    return {
        **main_run,
        "operation": "agent.draft",
        "typed_args": {"instruction_ref": main_run["typed_args"]["instruction_ref"]},
    }


async def test_draft_restores_server_session_and_exactly_one_confirmed_agent(db, client, main_run):
    body = draft(main_run)
    home = (await client.get(HOME)).json()
    assert home["builder_instruction_ref"] == body["typed_args"]["instruction_ref"]
    assert home["builder"] is None
    assert (await client.post(BUILDS, json={**body, "user_request": "forged"})).status_code == 422
    assert (
        await client.post(BUILDS, json={**body, "main": {**body["main"], "context_revision": 44}})
    ).status_code == 409
    assert (
        await client.post(BUILDS, json={**body, "conversation_id": str(uuid4())})
    ).status_code == 404
    assert not await db.scalar(select(BuilderSession.id))
    response = await client.post(BUILDS, json=body)
    assert response.status_code == 200, response.text
    opened = response.json()
    assert opened["status"] == "building" and not opened["agent_id"]
    assert (await client.post(BUILDS, json=body)).json() == opened
    assert (await client.get(HOME)).json()["builder"] == opened
    assert (await client.post(BUILDS, json={**body, "request_id": str(uuid4())})).json() == opened
    session = (await db.scalars(select(BuilderSession))).one()
    assert str(session.id) == opened["session_id"]
    assert (await db.scalars(select(MoldyStep))).one().source_ref == session.id
    assert (await db.scalars(select(MoldyWork))).one().operation == "agent.draft"
    assert (
        await db.scalar(
            select(func.count()).select_from(Agent).where(Agent.is_moldy_managed.is_(False))
        )
        == 0
    )
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Report",
        "name_ko": "보고서 도우미",
        "description": "정리",
        "system_prompt": "요약해 주세요.",
        "tools": [],
        "middlewares": [],
        "model_name": "gpt-4o-mini",
        "identity_mode": "per_user",
    }
    await db.commit()
    assert (await client.get(HOME)).json()["builder"]["status"] == "preview"
    first = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    second = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    assert first.id == second.id and not first.is_moldy_managed
    assert (await client.post(BUILDS, json=body)).json()["agent_id"] == str(first.id)
    assert (await client.get(HOME)).json()["builder"]["agent_id"] == str(first.id)
    assert (
        await db.scalar(
            select(func.count()).select_from(Agent).where(Agent.is_moldy_managed.is_(False))
        )
        == 1
    )


async def test_builder_is_not_an_exception_to_ownership_or_restrictions(db, client, main_run):
    body = draft(main_run)
    opened = (await client.post(BUILDS, json=body)).json()
    sid = opened["session_id"]
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.post(BUILDS, json=body)).status_code == 404
    assert (await client.get("/api/builder/" + sid)).status_code == 404
    assert (await client.put("/api/builder/" + sid + "/conversation")).status_code == 404
    org.settings = with_feature(org.settings, MOLDY_MAIN, None)
    await db.commit()
    assert (await client.get("/api/builder/" + sid)).status_code == 200
    assert (await client.get(HOME)).json()["builder"] == opened


async def test_no_authority_from_main_profile_and_recheck_on_resume(db, client, main_run):
    from tests.test_registration import GRANTED, _set

    body = draft(main_run)
    await _set(db, {"agent": GRANTED})
    assert (await client.get(HOME)).json()["builder_instruction_ref"] is None
    assert (await client.post(BUILDS, json=body)).status_code == 403
    assert not await db.scalar(select(BuilderSession.id))
    await _set(db, {})
    sid = (await client.post(BUILDS, json=body)).json()["session_id"]
    await _set(db, {"agent": GRANTED})
    assert (await client.get(HOME)).json()["builder"] is None
    assert (await client.put("/api/builder/" + sid + "/conversation")).status_code == 403
    assert (await client.post(BUILDS, json=body)).status_code == 403
    await _set(db, {})
    assert (await client.get(HOME)).json()["builder"]["session_id"] == sid


async def test_created_agent_is_the_only_skill_target_and_failure_does_not_rebuild(
    db, client, main_run, monkeypatch, tmp_path, account
):
    from uuid import UUID

    from fastapi import HTTPException

    from app.models.agent_trigger import AgentTrigger
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.skill import AgentSkillLink
    from app.services import moldy_links
    from tests.test_moldy_briefings import URL as CALENDAR
    from tests.test_moldy_briefings import preview
    from tests.test_moldy_links import URL, decide, install_memo

    prompt = "조사 에이전트를 만들고 메모 스킬을 붙여 줘. 몰디는 평일 아침 9시에 내 일정을 알려 줘."
    item = (await db.scalars(select(ConversationRunInput))).one()
    item.input_payload = {"messages": [{"role": "user", "content": prompt}]}
    await db.commit()
    sid, skill = await install_memo(db, client, monkeypatch, tmp_path)
    create = draft(main_run)
    response = await client.post(BUILDS, json=create)
    assert response.status_code == 200, response.text
    started = response.json()
    session = (await db.scalars(select(BuilderSession))).one()
    assert session.user_request == prompt
    plan = await preview(client, main_run, account)
    assert not await db.scalar(select(AgentTrigger))
    candidate = {
        "request_id": str(uuid4()),
        "operation": "review",
        "kind": "skill",
        "conversation_id": main_run["conversation_id"],
        "main": main_run["main"],
        "build_work_id": started["work_id"],
        "target_id": sid,
        "revision": skill["revision"],
    }
    assert (await client.post(URL, json=candidate)).status_code == 409
    assert not await db.scalar(select(AgentSkillLink))
    session.status = BuilderStatus.PREVIEW
    session.draft_config = {
        "name": "Report",
        "name_ko": "보고서 도우미",
        "description": "정리",
        "system_prompt": "요약해 주세요.",
        "tools": [],
        "middlewares": [],
        "model_name": "gpt-4o-mini",
        "identity_mode": "per_user",
    }
    await db.commit()
    created = await confirm_build(db, session.id, context=unit_context(TEST_USER_ID))
    agent_id = created.id
    main_id = (await client.get(HOME)).json()["agent_id"]
    assert main_id != str(agent_id)
    before = await db.scalar(select(func.count()).select_from(ConversationRun))
    assert (
        await client.post(URL, json={**candidate, "build_work_id": str(uuid4())})
    ).status_code == 404
    reject = await decide(client, candidate, operation="reject")
    rejected = await client.post(URL, json=reject)
    assert rejected.status_code == 200 and rejected.json()["state"] == "rejected"
    assert not await db.scalar(select(AgentSkillLink))
    assert not await db.scalar(select(AgentTrigger))
    scheduled = await client.post(CALENDAR, json=plan)
    assert scheduled.status_code == 200, scheduled.text
    assert (await client.post(CALENDAR, json=plan)).json() == scheduled.json()
    trigger = (await db.scalars(select(AgentTrigger))).one()
    assert str(trigger.agent_id) == main_id and trigger.agent_id != agent_id
    assert not await db.scalar(select(AgentSkillLink))
    candidate["request_id"] = str(uuid4())
    confirm = await decide(client, candidate)
    without = {k: v for k, v in confirm.items() if k != "build_work_id"}
    assert (await client.post(URL, json=without)).status_code == 404
    assert not await db.scalar(select(AgentSkillLink))
    with monkeypatch.context() as revoked:
        from app.services import agent_access_views

        async def refuse(db, authz, ctx, key, action):
            assert key == agent_id and action == "can_edit"
            raise HTTPException(status_code=403)

        revoked.setattr(agent_access_views, "authorized_agent", refuse)
        assert (await client.post(URL, json=confirm)).status_code == 403
    assert not await db.scalar(select(AgentSkillLink))
    with monkeypatch.context() as once:

        async def fail(*args, **kwargs):
            raise HTTPException(status_code=503, detail="temporarily unavailable")

        once.setattr(moldy_links, "update_agent", fail)
        assert (await client.post(URL, json=confirm)).status_code == 503
    assert not await db.scalar(select(AgentSkillLink))
    assert (await client.get(HOME)).json()["builder"]["agent_id"] == str(agent_id)
    result = await client.post(URL, json=confirm)
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "connected"
    assert result.json()["agent_id"] == str(agent_id)
    assert (await client.post(URL, json=confirm)).json() == result.json()
    assert (await db.execute(select(AgentSkillLink.agent_id, AgentSkillLink.skill_id))).one() == (
        agent_id,
        UUID(sid),
    )
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == before
    assert await db.scalar(select(func.count()).select_from(BuilderSession)) == 1
    assert (await client.post(BUILDS, json=create)).json()["agent_id"] == str(agent_id)
    step = await db.scalar(select(MoldyStep).where(MoldyStep.state == "connected"))
    assert step and step.source_ref == agent_id and step.predecessor_id
    origin = await db.get_one(MoldyStep, step.predecessor_id)
    assert origin.work_id == UUID(started["work_id"]) and origin.source_ref == session.id
    assert (await db.scalars(select(AgentTrigger.id))).one() == trigger.id
