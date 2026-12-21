from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.exceptions import AppError
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from app.models.moldy import MoldyContext
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, make_agent
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

ROUTE = "/api/moldy/delegations"


def review(body, target):
    return {
        "request_id": str(uuid4()),
        "conversation_id": body["conversation_id"],
        "main": body["main"],
        "instruction_ref": body["typed_args"]["instruction_ref"],
        "operation": "review",
        "target_id": str(target),
    }


async def followup(db, body):
    old = await db.get_one(ConversationRun, UUID(body["typed_args"]["instruction_ref"]))
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=UUID(body["conversation_id"]),
            root_agent_id=old.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="new",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="test")
    db.add(
        ConversationRunInput(
            conversation_id=run.conversation_id,
            agent_id=run.agent_id,
            run_id=run.id,
            user_id=TEST_USER_ID,
            client_request_id=str(uuid4()),
            source="chat",
            status="claimed",
            position=2,
            input_payload={
                "messages": [{"role": "user", "content": "새 연구 범위를 확인해 주세요."}]
            },
            attachment_ids=[],
        )
    )
    await transition_run(db, run, "completed")
    await db.commit()
    return {
        **body,
        "request_id": str(uuid4()),
        "typed_args": {**body["typed_args"], "instruction_ref": str(run.id)},
    }


@pytest.mark.parametrize("revoke", ["generation", "link"])
async def test_unlinked_candidate_needs_approval_and_new_snapshot(
    db, client, main_run, configured, monkeypatch, revoke
):
    from app.authz.independent_job_authority import require_job_authority

    launch = AsyncMock(return_value=None)
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    target = await make_agent(db, name="조사", model_id=configured, runtime_policy={"version": 1})
    db.add(AgentMemorySettings(agent_id=target.id, memory_policy_override="off"))
    await db.commit()
    data = review(main_run, target.id)
    res = await client.post(ROUTE, json=data)
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["action"] == "link" and proposal["instruction"] is None
    assert not await db.scalar(select(AgentSubAgentLink.parent_agent_id))
    link = {
        **data,
        "request_id": str(uuid4()),
        "operation": "link",
        "confirmation_id": proposal["confirmation_id"],
    }
    linked = await client.post(ROUTE, json=link)
    assert linked.status_code == 200, linked.text
    assert linked.json()["action"] == "next_turn"
    assert (await client.post(ROUTE, json=link)).json() == linked.json()
    assert (await db.scalars(select(AgentSubAgentLink.sub_agent_id))).one() == target.id
    res = await client.post(ROUTE, json=review(main_run, target.id))
    assert res.status_code in (404, 409), res.text
    assert not await db.scalar(select(IndependentChatJob.id))
    body = await followup(db, main_run)
    res = await client.post(ROUTE, json=review(body, target.id))
    assert res.status_code == 200, res.text
    assert res.json()["action"] == "delegate"
    assert res.json()["instruction"] == "새 연구 범위를 확인해 주세요."
    ref = {"target_id": str(target.id), "confirmation_id": res.json()["confirmation_id"]}
    body["typed_args"]["delegation"] = ref
    started = await client.post(WORK, json=body)
    assert started.status_code == 201, started.text
    replay = await client.post(WORK, json=body)
    assert replay.status_code == 200 and replay.json()["work_id"] == started.json()["work_id"]
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.child_agent_id == target.id and job.parent_agent_id != target.id
    assert str(job.child_conversation_id) not in started.text
    await require_job_authority(db, job, unit_context(TEST_USER_ID))
    launch.assert_awaited_once()
    if revoke == "link":
        from app.authz.agent_delegations import commit_and_apply
        from app.authz.runtime import runtime_authz
        from app.schemas.agent import AgentUpdate
        from app.services.agent_query_service import get_agent
        from app.services.agent_update_service import update_agent
        from app.services.tenants.versioning import etag

        ctx = unit_context(TEST_USER_ID)
        root = await get_agent(db, job.parent_agent_id, ctx)
        assert root
        child = await db.get_one(ConversationRun, job.child_run_id)
        await transition_run(db, child, "running", worker_instance_id="test")
        await transition_run(db, child, "completed")
        await db.commit()
        await update_agent(
            db,
            root,
            AgentUpdate(sub_agent_ids=[], confirm_delegation=True),
            context=ctx,
            expected_version=etag(root.updated_at),
        )
        await commit_and_apply(db, runtime_authz())
        new = await followup(db, main_run)
        own = await client.post(WORK, json=new)
        assert own.status_code == 201, own.text
        visible = own.json()["work_id"]
        hidden = started.json()["work_id"]
        assert (await client.get(WORK + "/" + visible)).status_code == 200
        assert (await client.get(WORK + "/" + hidden)).status_code == 404
        page = await client.get(WORK)
        assert page.status_code == 200, page.text
        assert [item["work_id"] for item in page.json()["items"]] == [visible]
        assert hidden not in page.text and not page.json()["next_cursor"]
        return
    context = (await db.scalars(select(MoldyContext))).one()
    context.active = False
    await db.commit()
    with pytest.raises(AppError) as error:
        await require_job_authority(db, job, unit_context(TEST_USER_ID))
    assert error.value.status == 404


async def test_no_unapproved_or_self_or_legacy_delegate(db, client, main_run, configured):
    run = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    target = await make_agent(db, name="미준비", model_id=configured, runtime_policy=None)
    await db.commit()
    assert (await client.post(ROUTE, json=review(main_run, run.agent_id))).status_code == 404
    assert (await client.post(ROUTE, json=review(main_run, target.id))).status_code == 409
    assert (await client.post(ROUTE, json=review(main_run, uuid4()))).status_code == 404
    assert not await db.scalar(select(AgentSubAgentLink.sub_agent_id))
    assert not await db.scalar(select(IndependentChatJob.id))


async def test_rejection_and_replaced_target_do_not_grant_access(db, client, main_run, configured):
    target = await make_agent(db, name="후보", model_id=configured, runtime_policy={"version": 1})
    db.add(AgentMemorySettings(agent_id=target.id, memory_policy_override="off"))
    await db.commit()
    data = review(main_run, target.id)
    card = await client.post(ROUTE, json=data)
    assert card.status_code == 200
    command = {
        **data,
        "operation": "reject",
        "request_id": str(uuid4()),
        "confirmation_id": card.json()["confirmation_id"],
    }
    assert (await client.post(ROUTE, json=command)).json()["action"] == "rejected"
    link = {**command, "request_id": str(uuid4()), "operation": "link"}
    assert (await client.post(ROUTE, json=link)).status_code == 409
    card = await client.post(ROUTE, json={**data, "request_id": str(uuid4())})
    assert card.status_code == 200
    link["confirmation_id"] = card.json()["confirmation_id"]
    target.name = "다른 대상"
    await db.commit()
    assert (await client.post(ROUTE, json=link)).status_code == 409
    assert not await db.scalar(select(AgentSubAgentLink.sub_agent_id))
    assert not await db.scalar(select(IndependentChatJob.id))


async def test_managed_link_is_never_an_implicit_chat_tool(db, main_run):
    from unittest.mock import Mock

    from app.agent_runtime.subagents import build_subagents_config
    from app.services.agent_query_service import get_agent
    from app.services.prepared_run_children import resolve_prepared_children

    run = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    assert run.agent_id
    root = await get_agent(db, run.agent_id, unit_context(TEST_USER_ID))
    assert root and root.is_moldy_managed
    cfg = Mock(room_text_only=False, org_context=unit_context(TEST_USER_ID))
    cfg.access_plan.sub_agent_links = [Mock(sub_agent=None)]
    cfg.access_plan.sub_agent_links[0].sub_agent = Mock(model=None)
    resolved = await resolve_prepared_children(
        db, root, cfg, Mock(), is_trigger_mode=False, write_policy=AsyncMock()
    )
    assert not resolved.children and not resolved.secret_values
    assert await build_subagents_config(root, db=db, parent_cfg=cfg, is_trigger_mode=False) == (
        [],
        {},
    )


@pytest.mark.parametrize("revoked", ["deleted", "broken", "replaced"])
async def test_link_replay_checks_current_connection(db, client, main_run, configured, revoked):
    target = await make_agent(
        db, name="released-private-researcher", model_id=configured, runtime_policy={"version": 1}
    )
    db.add(AgentMemorySettings(agent_id=target.id, memory_policy_override="off"))
    await db.commit()
    data = review(main_run, target.id)
    proposal = (await client.post(ROUTE, json=data)).json()
    body = {
        **data,
        "operation": "link",
        "request_id": str(uuid4()),
        "confirmation_id": proposal["confirmation_id"],
    }
    linked = await client.post(ROUTE, json=body)
    assert linked.status_code == 200 and linked.json()["action"] == "next_turn"
    assert (await client.post(ROUTE, json=body)).json() == linked.json()
    link = (await db.scalars(select(AgentSubAgentLink))).one()
    if revoked == "broken":
        link.link_status = "broken"
    else:
        parent = link.parent_agent_id
        await db.delete(link)
        await db.flush()
        if revoked == "replaced":
            db.add(AgentSubAgentLink(parent_agent_id=parent, sub_agent_id=target.id))
    await db.commit()
    stale = await client.post(ROUTE, json=body)
    assert stale.status_code == 409
    for field in ("next_turn", data["target_id"], target.name, body["confirmation_id"]):
        assert field not in stale.text
    links = (await db.scalars(select(AgentSubAgentLink))).all()
    assert len(links) == (0 if revoked == "deleted" else 1)
    if revoked == "broken":
        assert links[0].link_status == "broken"
    assert not await db.scalar(select(IndependentChatJob.id))


async def test_work_page_counts_readable_rows_across_hidden_batches(db, client, main_run):
    from datetime import UTC, datetime, timedelta

    from app.models.moldy import MoldyStep, MoldyWork
    from app.services.moldy_sessions import owner

    now = datetime.now(UTC)
    actor = owner(unit_context(TEST_USER_ID))
    visible = []
    for index in range(63):
        hidden = index < 41 or index == 61
        work = MoldyWork(
            **actor,
            id=uuid4(),
            conversation_id=UUID(main_run["conversation_id"]),
            main_generation=main_run["main"]["main_generation"],
            execution_mode="delegated" if hidden else "self",
            operation="task.start",
            state="running" if hidden else "waiting_capacity",
            updated_at=now - timedelta(minutes=index),
        )
        db.add(work)
        await db.flush()
        db.add(
            MoldyStep(
                **actor,
                work_id=work.id,
                step_key="research",
                state=work.state,
                original_run_id=UUID(main_run["typed_args"]["instruction_ref"]),
                independent_job_id=uuid4() if hidden else None,
            )
        )
        if not hidden:
            visible.append(str(work.id))
    await db.commit()
    page = (await client.get(WORK)).json()
    assert [item["work_id"] for item in page["items"]] == visible[:20]
    assert page["next_cursor"] == visible[19]
    second = (await client.get(WORK, params={"cursor": page["next_cursor"]})).json()
    assert [item["work_id"] for item in second["items"]] == visible[20:]
    assert second["next_cursor"] is None


@pytest.mark.parametrize("mode", ["self", "delegated", "revoked", "stale"])
async def test_capacity_turn_stays_with_its_source_execution_after_continue(
    db, client, configured, main_run, mode
):
    from app.authz.moldy_turns import next_turns
    from app.models.moldy import MoldyStep, MoldyWork
    from app.models.organization import Tenant
    from app.services.moldy_turns import dispatch, reject_turn
    from tests.test_moldy_handover import changed, follow
    from tests.test_moldy_sessions import HOME, SESSIONS

    ctx = unit_context(TEST_USER_ID)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    tenant.limits = {"concurrent_run_limit": 2}
    await db.commit()
    target = (
        await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    ).agent_id
    delegated = mode in ("delegated", "revoked")
    if delegated:
        researcher = await make_agent(
            db, name="조사", model_id=configured, runtime_policy={"version": 1}
        )
        target = researcher.id
        db.add(AgentMemorySettings(agent_id=target, memory_policy_override="off"))
        await db.commit()
        data = review(main_run, target)
        proposal = await client.post(ROUTE, json=data)
        assert proposal.json()["action"] == "link"
        linked = await client.post(
            ROUTE,
            json={
                **data,
                "operation": "link",
                "request_id": str(uuid4()),
                "confirmation_id": proposal.json()["confirmation_id"],
            },
        )
        assert linked.json()["action"] == "next_turn"

    await changed(db)
    assert (await client.get(HOME)).json()["handover_required"]
    result = await client.post(SESSIONS, json=follow(main_run))
    assert result.status_code == 200, result.text
    successor = result.json()
    cid = successor["execution_conversation_id"]
    assert cid != main_run["conversation_id"] == successor["main_conversation_id"]
    body = await followup(
        db,
        {**main_run, "conversation_id": cid, "main": {k: successor[k] for k in main_run["main"]}},
    )
    if delegated:
        card = await client.post(ROUTE, json=review(body, target))
        assert card.json()["action"] == "delegate", card.text
        body["typed_args"]["delegation"] = {
            "target_id": str(target),
            "confirmation_id": card.json()["confirmation_id"],
        }
    first = await client.post(WORK, json=body)
    assert first.status_code == 202, first.text
    assert first.json()["waiting_for"] == "capacity"
    replay = await client.post(WORK, json=body)
    assert replay.status_code == 200 and replay.json() == first.json()
    wid = UUID(first.json()["work_id"])
    assert await next_turns(db) == [(ctx, wid)]
    if mode == "revoked":
        await db.delete((await db.scalars(select(AgentSubAgentLink))).one())
        await db.commit()
    if mode == "stale":
        run = await db.get_one(ConversationRun, UUID(body["typed_args"]["instruction_ref"]))
        run.metadata_json = {**(run.metadata_json or {}), "moldy_context_policy": "retired"}
        await db.commit()
        moved = await client.post(SESSIONS, json=follow(body))
        assert moved.status_code == 200 and moved.json()["execution_conversation_id"] != cid
    if mode in ("revoked", "stale"):
        with pytest.raises(AppError) as exc:
            await dispatch(db, ctx, wid)
        assert exc.value.status in (403, 404, 409)
        await db.rollback()
        await reject_turn(db, ctx, wid)
        assert (await db.get_one(MoldyWork, wid)).state == "failed"
        assert not await db.scalar(select(IndependentChatJob))
        return
    accepted = await dispatch(db, ctx, wid)
    assert accepted and accepted.input_id
    await db.commit()
    assert not await dispatch(db, ctx, wid)
    job = (await db.scalars(select(IndependentChatJob))).one()
    step = (await db.scalars(select(MoldyStep).filter_by(work_id=wid))).one()
    assert step.independent_job_id == job.id == accepted.job.id
    assert job.parent_conversation_id == UUID(cid)
    assert job.parent_run_id == UUID(body["typed_args"]["instruction_ref"])
    assert job.child_agent_id == target
    from app.async_tasks import slots
    from app.services.independent_job_runs import agent_task_runs

    assert [r.job_id for r in await agent_task_runs(db, UUID(cid), ctx)] == [job.id]
    assert await slots.parent_of_run(db, ctx, job.child_run_id) == UUID(cid)
    assert (await db.get_one(MoldyWork, wid)).conversation_id == UUID(main_run["conversation_id"])
    assert (await db.get_one(ConversationRunInput, accepted.input_id)).run_id == job.child_run_id


async def test_continuing_main_preserves_open_task_limit(db, client, main_run, monkeypatch):
    from app.feature_settings import ASYNC_MAX_OPEN, with_feature
    from app.models.organization import Organization
    from app.schemas.moldy import MainContext
    from app.services.independent_job_runs import agent_task_runs
    from app.services.moldy_handover import mark_pressure
    from tests.test_moldy_handover import follow
    from tests.test_moldy_sessions import SESSIONS

    ctx = unit_context(TEST_USER_ID)
    organization = await db.get_one(Organization, ctx.org_id)
    organization.settings = with_feature(organization.settings, ASYNC_MAX_OPEN, "5")
    await db.commit()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    for _ in range(3):
        assert (
            await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
        ).status_code == 201
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    await mark_pressure(db, ctx, parent, MainContext.model_validate(main_run["main"]))
    await db.commit()
    result = await client.post(SESSIONS, json=follow(main_run))
    assert result.status_code == 200, result.text
    successor = result.json()
    cid = successor["execution_conversation_id"]
    assert cid != main_run["conversation_id"]
    body = await followup(
        db,
        {**main_run, "conversation_id": cid, "main": {k: successor[k] for k in main_run["main"]}},
    )
    for _ in range(2):
        assert (
            await client.post(WORK, json={**body, "request_id": str(uuid4())})
        ).status_code == 201
    refused = await client.post(WORK, json=body)
    assert refused.status_code == 409 and "MOLDY_TASK_LIMIT" in refused.text
    jobs = (await db.scalars(select(IndependentChatJob))).all()
    assert len(jobs) == 5
    for execution in (UUID(main_run["conversation_id"]), UUID(cid)):
        runs = await agent_task_runs(db, execution, ctx)
        assert {run.job_id for run in runs if run.open} == {job.id for job in jobs}


async def test_only_the_owners_review_guides_configuration_without_updating_it(
    db, client, main_run, configured
):
    target = await make_agent(db, name="시범 담당자", model_id=configured, runtime_policy=None)
    await db.commit()
    first = await client.post(ROUTE, json=review(main_run, target.id))
    assert first.status_code == 409
    assert first.json()["error"]["code"] == "MOLDY_RESEARCH_RUNTIME"
    assert target.name not in first.text
    await db.refresh(target)
    assert target.runtime_policy is None
    target.runtime_policy = {"version": 1}
    memory = AgentMemorySettings(agent_id=target.id, memory_policy_override="ask")
    db.add(memory)
    await db.commit()
    second = await client.post(ROUTE, json=review(main_run, target.id))
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "MOLDY_RESEARCH_MEMORY"
    assert target.name not in second.text
    missing = await client.post(ROUTE, json=review(main_run, uuid4()))
    assert missing.status_code == 404
    assert "MOLDY_RESEARCH_" not in missing.text
    await db.refresh(memory)
    assert memory.memory_policy_override == "ask"
    assert not await db.scalar(select(AgentSubAgentLink.sub_agent_id))
    assert not await db.scalar(select(IndependentChatJob.id))
    memory.memory_policy_override = "off"
    await db.commit()
    ready = await client.post(ROUTE, json=review(main_run, target.id))
    assert ready.status_code == 200 and ready.json()["action"] == "link"
    assert not await db.scalar(select(IndependentChatJob.id))
