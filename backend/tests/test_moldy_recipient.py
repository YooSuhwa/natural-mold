from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.authz.independent_job_authority import require_job_authority
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings, MemoryRecallRun
from app.models.skill import AgentSkillLink, Skill
from tests.authz.d04_support import authz as authz
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, make_agent
from tests.test_moldy_delegations import ROUTE, followup, review
from tests.test_moldy_links import URL, decide, install_memo
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


@pytest.fixture
async def pair(db, client, main_run, configured, monkeypatch, tmp_path):
    sid, skill = await install_memo(db, client, monkeypatch, tmp_path)
    agents = []
    for _ in range(2):
        agent = await make_agent(
            db,
            name="기술 리서처",
            model_id=configured,
            runtime_policy={"version": 1},
            description="기술 조사와 보고서",
            system_prompt="HIDDEN",
        )
        db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
        agents.append(agent)
    await db.commit()
    found = await client.post(
        "/api/moldy/candidates/search", json={"trigger": "@", "kinds": ["agent"], "query": "리서처"}
    )
    items = {item["id"]: item for item in found.json()["items"]}
    assert len(items) == 2

    def request(agent):
        return {
            "request_id": str(uuid4()),
            "operation": "review",
            "conversation_id": main_run["conversation_id"],
            "main": main_run["main"],
            "kind": "skill",
            "target_id": sid,
            "revision": skill["revision"],
            "recipient": {"id": str(agent.id), "revision": items[str(agent.id)]["revision"]},
        }

    return agents[0], request(agents[0]), request(agents[1])


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_pair_is_bound_and_separate_from_delegation(
    db, client, main_run, pair, monkeypatch, tmp_path
):
    target, body, other = pair
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    card = await client.post(URL, json=body)
    assert card.status_code == 200, card.text
    assert card.json()["agent_id"] == str(target.id) and card.json()["agent_name"] == target.name
    assert card.json()["state"] == "connect"
    assert "HIDDEN" not in card.text
    confirm = {
        **body,
        "request_id": str(uuid4()),
        "operation": "confirm",
        "confirmation_id": card.json()["confirmation_id"],
    }
    assert not await db.scalar(select(AgentSkillLink))
    assert (
        await client.post(URL, json={**confirm, "recipient": other["recipient"]})
    ).status_code in (404, 409)
    assert not await db.scalar(select(AgentSkillLink))
    started = await client.post(URL, json=confirm)
    assert started.status_code == 200 and started.json()["state"] == "connected", started.text
    assert (await client.post(URL, json=confirm)).json() == started.json()
    assert (await client.post(URL, json={**confirm, "request_id": str(uuid4())})).status_code == 409
    row = (await db.scalars(select(AgentSkillLink))).one()
    assert row.agent_id == target.id and str(row.skill_id) == body["target_id"]
    assert not await db.scalar(select(IndependentChatJob))
    review_request = review(main_run, target.id)
    res = await client.post(ROUTE, json=review_request)
    assert res.status_code == 200 and res.json()["action"] == "link", res.text
    link = {
        **review_request,
        "operation": "link",
        "request_id": str(uuid4()),
        "confirmation_id": res.json()["confirmation_id"],
    }
    assert (await client.post(ROUTE, json=link)).json()["action"] == "next_turn"
    work = await followup(db, main_run)
    preview = await client.post(ROUTE, json=review(work, target.id))
    assert preview.status_code == 200 and preview.json()["action"] == "delegate", preview.text
    assert not await db.scalar(select(IndependentChatJob))
    work["typed_args"]["delegation"] = {
        "target_id": str(target.id),
        "confirmation_id": preview.json()["confirmation_id"],
    }
    assert (await client.post(WORK, json=work)).status_code == 201
    assert (await client.post(WORK, json=work)).status_code == 200
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.child_agent_id == target.id
    await require_job_authority(db, job, unit_context(TEST_USER_ID))
    launch.assert_awaited_once()
    from app.exceptions import AppError
    from tests.sqlite_test_engine import TestSession
    from tests.test_moldy_linked_self import isolated_preparation

    await db.commit()
    cfg = await isolated_preparation(db, job, tmp_path / "work")
    assert cfg.agent_skills
    assert [s["id"] for s in cfg.agent_skills] == [body["target_id"]]
    receipt = select(MemoryRecallRun.agent_id).where(
        MemoryRecallRun.run_id == str(job.child_run_id)
    )
    assert (await db.scalars(receipt)).one() == target.id
    async with TestSession() as observer:
        assert not (await observer.scalars(receipt)).all()
    await db.commit()
    async with TestSession() as observer:
        assert (await observer.scalars(receipt)).one() == target.id
    skill = await db.get_one(Skill, UUID(body["target_id"]))
    skill.is_dirty = True
    await db.commit()
    with pytest.raises(AppError):
        await require_job_authority(db, job, unit_context(TEST_USER_ID))
    await db.rollback()
    assert (await client.post(URL, json=confirm)).status_code in (404, 409)


@pytest.mark.parametrize("case", ["agent", "skill", "reject", "dirty", "archived", "scope", "mode"])
async def test_recipient_rechecked_before_commit(db, client, pair, case):
    target, body, _ = pair
    confirm = await decide(client, body, "reject" if case == "reject" else "confirm")
    skill = await db.get_one(Skill, UUID(body["target_id"]))
    if case == "agent":
        target.updated_at += timedelta(seconds=1)
    elif case == "skill":
        skill.updated_at += timedelta(seconds=1)
    elif case == "dirty":
        skill.is_dirty = True
    elif case == "archived":
        target.archived_at = target.updated_at
    elif case == "scope":
        confirm["main"]["context_revision"] += 1
    elif case == "mode":
        del confirm["recipient"]
    await db.commit()
    result = await client.post(URL, json=confirm)
    if case == "reject":
        assert result.status_code == 200 and result.json()["state"] == "rejected"
        assert (await client.post(URL, json=confirm)).json() == result.json()
    else:
        assert result.status_code in (403, 404, 409), result.text
    assert not await db.scalar(select(AgentSkillLink))
    assert not await db.scalar(select(IndependentChatJob))


async def test_edit_permission_revoked_after_review(client, db, pair, main_run, configured, authz):
    from app.models.moldy import MoldyProfile
    from tests.authz.d04_support import allow

    target, body, _ = pair
    confirm = await decide(client, body)
    root = await db.scalar(select(MoldyProfile.agent_id))
    authz.use(
        allow(
            ("can_run", f"agent:{root}"),
            ("can_run", f"agent:{target.id}"),
            ("can_use", f"llm_model:{configured}"),
        )
    )
    denied = await client.post(URL, json=confirm)
    assert denied.status_code in (403, 404)
    assert not await db.scalar(select(AgentSkillLink))
    authz.use(allow(("can_run", f"agent:{root}"), ("can_view_config", f"agent:{target.id}")))
    assert (await client.post(ROUTE, json=review(main_run, target.id))).status_code in (403, 404)
    assert (await client.post(URL, json={**body, "request_id": str(uuid4())})).status_code in (
        403,
        404,
    )
    assert not await db.scalar(select(IndependentChatJob))


async def test_selected_pair_shows_only_a_review_and_scopes_role_and_recent(
    db, client, main_run, pair
):
    from datetime import UTC, datetime

    from app.agent_runtime.moldy_platform import NAME, ReadRequest
    from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.organization import Organization, Tenant
    from app.schemas.moldy import MainContext
    from app.schemas.moldy_selection import ComposerRefs
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_state import transition_run
    from app.services.moldy_platform import read
    from app.services.moldy_selections import bind
    from tests.test_moldy_sessions import HOME

    target, body, other = pair
    ctx = unit_context(TEST_USER_ID)
    org = await db.get_one(Organization, ctx.org_id)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    for scope in (org, tenant):
        scope.settings = with_feature(scope.settings, CHAT_PAST_CONVERSATIONS, True)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    for aid, title in [(target.id, "조사 기록"), (UUID(other["recipient"]["id"]), "동명이인")]:
        owner = {
            "user_id": ctx.user_id,
            "org_id": ctx.org_id,
            "tenant_id": ctx.tenant_id,
            "agent_id": aid,
        }
        conv = Conversation(
            **owner,
            source="ui",
            last_activity_at=datetime.now(UTC).replace(tzinfo=None),
            title=title,
            agent_name_snapshot=target.name,
        )
        db.add(conv)
        await db.flush()
        db.add(
            ConversationRun(
                **owner,
                conversation_id=conv.id,
                source="chat",
                status="completed",
                run_source="CHAT",
                input_preview="PRIVATE",
                started_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
    text = "@기술 리서처에 /memo를 붙여줘"
    q = ConversationRunInput(
        conversation_id=parent.conversation_id,
        agent_id=parent.agent_id,
        user_id=ctx.user_id,
        client_request_id=str(uuid4()),
        source="chat",
        status="pending",
        position=2,
        input_payload={"messages": [{"role": "user", "content": text}]},
        attachment_ids=[],
    )
    db.add(q)
    await db.flush()
    refs = ComposerRefs.model_validate(
        {
            "version": 1,
            "bindings": [
                {"kind": "agent", "key": "a", **body["recipient"]},
                {
                    "kind": "skill",
                    "key": "s",
                    "id": body["target_id"],
                    "revision": body["revision"],
                },
            ],
            "segments": [
                {"ref": "a", "display": "@기술 리서처"},
                {"text": "에 "},
                {"ref": "s", "display": "/memo"},
                {"text": "를 붙여줘"},
            ],
        }
    )
    await bind(db, ctx, q, MainContext.model_validate(body["main"]), refs, None)
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=ctx,
            source="chat",
            input_preview=None,
            run_metadata={
                "queue_input_id": str(q.id),
                "moldy_selection_input": str(q.id),
                NAME: body["main"],
            },
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-pair")
    q.run_id = run.id
    q.status = "claimed"
    await db.commit()
    intro = await read(db, run, ReadRequest(kind="agent"))
    assert intro["items"][0]["description"] == target.description and "HIDDEN" not in str(intro)
    recent = await read(db, run, ReadRequest(kind="recent_sessions"))
    assert [item["title"] for item in recent["items"]] == ["조사 기록"]
    assert "PRIVATE" not in str(recent)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    assert await read(db, run, ReadRequest(kind="recent_sessions")) == {"unavailable": True}
    await transition_run(db, run, "completed")
    await db.commit()
    home = await client.get(HOME)
    assert home.status_code == 200, home.text
    assert home.json()["skill_pair"] == {
        "recipient": body["recipient"],
        "skill": {"id": body["target_id"], "revision": body["revision"]},
        "agent_name": target.name,
        "skill_name": "memo",
    }
    assert not await db.scalar(select(AgentSkillLink))
    assert not await db.scalar(select(IndependentChatJob))
    answer = await client.post(URL, json=await decide(client, body))
    assert answer.status_code == 200, answer.text
    assert not (await client.get(HOME)).json().get("skill_pair")
    from app.services.moldy_introduction import introductions

    await db.refresh(target)
    choice = {"id": str(target.id), "revision": target.updated_at.isoformat(), "label": target.name}
    facts = await introductions(db, ctx, [choice])
    assert facts[0]["capabilities"] == ["memo"]
    assert "HIDDEN" not in str(facts)
    assert not await db.scalar(select(IndependentChatJob))


async def test_existing_recipient_approval_rechecks_both_grants_and_replay(
    db, client, pair, configured, authz
):
    from app.models.moldy import MoldyProfile
    from tests.authz.d04_support import allow

    target, body, _ = pair
    root = await db.scalar(select(MoldyProfile.agent_id))
    active = allow(
        ("can_run", f"agent:{root}"),
        ("can_run", f"agent:{target.id}"),
        ("can_use", f"llm_model:{configured}"),
    )
    edit = allow(("can_edit", f"agent:{target.id}"))
    use = allow(("can_use", f"skill:{body['target_id']}"))
    authz.use(active | edit | use)
    confirm = await decide(client, body)
    authz.use(active | edit)
    assert (await client.post(URL, json=confirm)).status_code in (403, 404)
    assert not await db.scalar(select(AgentSkillLink))
    authz.use(active | edit | use)
    accepted = await client.post(URL, json=confirm)
    assert accepted.status_code == 200, accepted.text
    authz.use(active | use)
    assert (await client.post(URL, json=confirm)).status_code in (403, 404)
    authz.use(active | edit | use)
    assert (await client.post(URL, json=confirm)).json() == accepted.json()
    target.updated_at += timedelta(seconds=5)
    await db.commit()
    assert (await client.post(URL, json=confirm)).status_code == 409
    assert (await db.scalars(select(AgentSkillLink.agent_id))).all() == [target.id]


async def test_recipient_cannot_use_another_mode_or_a_stale_policy(db, client, pair):
    from app.models.organization import Tenant

    _, body, _ = pair
    for extra in [{"kind": "mcp_tool"}, {"build_work_id": str(uuid4())}]:
        assert (await client.post(URL, json={**body, **extra})).status_code == 422
    confirm = await decide(client, body)
    tenant = await db.get_one(Tenant, unit_context(TEST_USER_ID).tenant_id)
    await db.refresh(tenant)
    tenant.updated_at += timedelta(seconds=3)
    await db.commit()
    assert (await client.post(URL, json=confirm)).status_code == 409
    assert not await db.scalar(select(AgentSkillLink))


async def test_unreviewed_skill_still_blocks_research(db, client, main_run, pair):
    target, body, _ = pair
    db.add(
        AgentSkillLink(
            agent_id=target.id, skill_id=UUID(body["target_id"]), delegated_by=TEST_USER_ID
        )
    )
    await db.commit()
    res = await client.post(ROUTE, json=review(main_run, target.id))
    assert res.status_code == 409
    assert not await db.scalar(select(IndependentChatJob))


async def test_runner_intro_omits_config_and_revoked_targets(db, client, pair, authz, monkeypatch):
    from app.exceptions import AppError
    from app.services import moldy_introduction
    from tests.authz.d04_support import allow

    target, body, _ = pair
    assert (await client.post(URL, json=await decide(client, body))).status_code == 200
    await db.refresh(target)
    ctx = unit_context(TEST_USER_ID)
    choice = {"id": str(target.id), "label": target.name, "revision": target.updated_at.isoformat()}
    run = allow(("can_run", f"agent:{target.id}"), ("can_use", f"skill:{body['target_id']}"))
    service = authz.use(run)
    monkeypatch.setattr(moldy_introduction, "current_authz", lambda: service)
    limited = await moldy_introduction.introductions(db, ctx, [choice])
    assert limited == [{"description": "기술 조사와 보고서", "examples": [], "capabilities": []}]
    assert not await db.scalar(select(IndependentChatJob))
    service = authz.use()
    with pytest.raises(AppError):
        await moldy_introduction.introductions(db, ctx, [choice])


async def test_agent_link_choice_requires_edit_on_the_visible_main_page(
    db, client, pair, configured, authz
):
    from app.models.moldy import MoldyProfile
    from tests.authz.d04_support import allow

    target, body, other = pair
    root = await db.scalar(select(MoldyProfile.agent_id))
    reader = other["recipient"]["id"]
    visible = allow(
        ("can_run", f"agent:{root}"),
        ("can_use", f"llm_model:{configured}"),
        ("can_run", f"agent:{target.id}"),
        ("can_run", f"agent:{reader}"),
    )

    async def choices(trigger: str) -> dict[str, list[str]]:
        result = await client.post(
            "/api/moldy/candidates/search",
            json={
                "trigger": trigger,
                "kinds": ["agent"],
                "query": "리서처",
                "conversation_id": body["conversation_id"],
            },
        )
        assert result.status_code == 200, result.text
        return {row["id"]: row["allowed_intents"] for row in result.json()["items"]}

    authz.use(visible | allow(("can_edit", f"agent:{target.id}")))
    assert await choices("+") == {str(target.id): ["view", "review_link"], reader: ["view"]}
    readonly = {str(target.id): ["view"], reader: ["view"]}
    assert await choices("@") == readonly
    authz.use(visible)
    assert await choices("+") == readonly
    assert not await db.scalar(select(AgentSkillLink))
    assert not await db.scalar(select(IndependentChatJob))
