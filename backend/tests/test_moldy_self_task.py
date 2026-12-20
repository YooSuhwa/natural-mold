from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.model import Model
from app.models.moldy import MoldyStep, MoldyWork
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_sessions import SESSIONS, request
from tests.test_moldy_sessions import configured as configured

WORK = "/api/moldy/work"


@pytest.fixture
async def main_run(db, client, configured, monkeypatch):
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    model = await db.get_one(Model, configured)
    model.provider = "openai"
    model.model_name = "gpt-4o-mini"
    await db.commit()
    opened = await client.post(SESSIONS, json=request())
    assert opened.status_code == 200, opened.text
    data = opened.json()
    cid = UUID(data["conversation_id"])
    aid = UUID(data["agent_id"])
    context = unit_context(TEST_USER_ID)
    conv = await db.get_one(Conversation, cid)
    conv.source = "ui"
    await db.commit()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=aid,
            context=context,
            source="chat",
            input_preview="original",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="test-main")
    item = ConversationRunInput(
        conversation_id=cid,
        agent_id=aid,
        run_id=run.id,
        user_id=TEST_USER_ID,
        client_request_id=str(uuid4()),
        source="chat",
        status="claimed",
        position=1,
        input_payload={
            "messages": [{"role": "user", "content": "공개 자료의 쟁점을 정리해 주세요."}]
        },
        attachment_ids=[],
    )
    db.add(item)
    await transition_run(db, run, "completed")
    await db.commit()
    return {
        "request_id": str(uuid4()),
        "conversation_id": str(cid),
        "operation": "task.start",
        "typed_args": {"instruction_ref": str(run.id), "format": "text"},
        "main": {
            k: data[k]
            for k in (
                "main_conversation_id",
                "main_generation",
                "context_revision",
                "checkpoint_id",
            )
        },
    }


async def test_self_task_no_delegate_atomic_replay_and_user_stop(db, client, main_run, monkeypatch):
    from app.authz.independent_job_authority import require_job_authority
    from app.exceptions import AppError

    forged = {**main_run, "typed_args": {**main_run["typed_args"], "target_id": str(uuid4())}}
    assert (await client.post(WORK, json=forged)).status_code == 422
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    first = await client.post(WORK, json=main_run)
    assert first.status_code == 201, first.text
    assert first.json()["state"] == "queued"
    replay = await client.post(WORK, json=main_run)
    assert replay.status_code == 200 and replay.json() == first.json()
    launch.assert_awaited_once()
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.origin == "user" and job.parent_agent_id == job.child_agent_id
    assert job.parent_conversation_id != job.child_conversation_id
    for table in (Agent, MoldyStep, MoldyWork):
        assert await db.scalar(select(func.count()).select_from(table)) == 1
    assert (await db.scalars(select(MoldyStep))).one().independent_job_id == job.id
    assert (await client.get(WORK + "/" + first.json()["work_id"])).json() == first.json()
    assert (await client.get(WORK)).json()["items"] == [first.json()]
    from app.schemas.moldy import MainContext
    from app.services.moldy_tasks import work_page

    binding = MainContext.model_validate(main_run["main"])
    page = await work_page(db, unit_context(TEST_USER_ID), None, main=binding)
    assert [str(item.work_id) for item in page.items] == [first.json()["work_id"]]
    other = binding.model_copy(update={"main_generation": binding.main_generation + 1})
    assert not (await work_page(db, unit_context(TEST_USER_ID), None, main=other)).items

    endpoint = (
        f"/api/conversations/{job.parent_conversation_id}/runs/{job.parent_run_id}/independent-jobs"
    )
    assert (
        await client.post(
            endpoint,
            json={
                "request_id": str(uuid4()),
                "target_id": str(job.parent_agent_id),
                "instruction": "same",
            },
        )
    ).status_code == 404
    ctx = unit_context(TEST_USER_ID)
    await require_job_authority(db, job, ctx)
    await db.commit()
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", False)
    with pytest.raises(AppError):
        await require_job_authority(db, job, ctx)


async def test_self_task_failures_leave_no_job(db, client, main_run, monkeypatch):
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", False)
    assert (await client.post(WORK, json=main_run)).status_code == 409
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    assert (
        await client.post(
            WORK, json={**main_run, "main": {**main_run["main"], "main_generation": 1}}
        )
    ).status_code == 409
    assert (
        await client.post(
            WORK,
            json={
                **main_run,
                "typed_args": {**main_run["typed_args"], "instruction_ref": str(uuid4())},
            },
        )
    ).status_code == 404
    for table in (IndependentChatJob, MoldyWork, MoldyStep):
        assert await db.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.parametrize("rotate", [False, True])
async def test_self_task_stops_only_the_original_child(client, db, main_run, monkeypatch, rotate):
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    home = (await client.get("/api/moldy/home")).json()
    assert (
        home["can_start_self_task"]
        and home["instruction_ref"] == main_run["typed_args"]["instruction_ref"]
    )
    view = (await client.post(WORK, json=main_run)).json()
    path = f"{WORK}/{view['work_id']}/actions"
    body = {
        "action_id": str(uuid4()),
        "action": "cancel",
        "expected_revision": 1,
        "step_id": view["steps"][0]["step_id"],
        "main": main_run["main"],
    }
    for invalid in (
        {"expected_revision": 2},
        {"step_id": str(uuid4())},
        {"main": {**body["main"], "context_revision": 2}},
    ):
        assert (await client.post(path, json={**body, **invalid})).status_code == 409
    if rotate:
        await rotate_after_start(db, client, main_run, path, body)
    stopped = await client.post(path, json=body)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["revision"] == 2
    assert (await client.post(path, json=body)).json() == stopped.json()
    assert (await client.post(path, json={**body, "action_id": str(uuid4())})).status_code == 409
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.cancel_requested_at is not None
    assert (await db.get_one(ConversationRun, job.parent_run_id)).status == "completed"


async def test_self_task_open_limit_counts_user_origin(client, db, main_run, monkeypatch):
    from app.feature_settings import ASYNC_MAX_OPEN, with_feature
    from app.models.organization import Organization
    from tests.authz.unit_scope_fixture import TEST_ORG_ID

    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, ASYNC_MAX_OPEN, "5")
    await db.commit()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    for _ in range(5):
        result = await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
        assert result.status_code == 201, result.text
    refused = await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
    assert refused.status_code == 409 and "MOLDY_TASK_LIMIT" in refused.text
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 5


@pytest.mark.parametrize("cap", [1, 2])
async def test_capacity_defers_without_creating_a_child_and_preserves_one_turn(
    db, client, main_run, monkeypatch, cap
):
    from app.models.organization import Tenant

    tenant = await db.get_one(Tenant, unit_context(TEST_USER_ID).tenant_id)
    tenant.limits = {"concurrent_run_limit": cap}
    await db.commit()
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    first = await client.post(WORK, json=main_run)
    assert first.status_code == 202, first.text
    assert first.json()["steps"][0]["independent_job_id"] is None
    replay = await client.post(WORK, json=main_run)
    assert replay.status_code == 200 and replay.json() == first.json()
    second = await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
    assert second.status_code == 202
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 0
    launch.assert_not_awaited()

    from app.authz.moldy_turns import next_turns
    from app.services.moldy_turns import dispatch

    ctx = unit_context(TEST_USER_ID)
    turns = await next_turns(db)
    assert turns == [(ctx, UUID(first.json()["work_id"]))]
    accepted = await dispatch(db, *turns[0])
    assert accepted
    await db.commit()
    assert not await dispatch(db, *turns[0])
    next_row = (ctx, UUID(second.json()["work_id"]))
    assert await next_turns(db) == [next_row]
    assert not await dispatch(db, *next_row)
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 1
    await db.commit()
    body = {
        "action_id": str(uuid4()),
        "action": "cancel",
        "expected_revision": 1,
        "step_id": second.json()["steps"][0]["step_id"],
        "main": main_run["main"],
    }
    stopped = await client.post(f"{WORK}/{next_row[1]}/actions", json=body)
    assert stopped.status_code == 200 and stopped.json()["state"] == "canceled"
    assert not await dispatch(db, *next_row)
    assert await next_turns(db) == []


@pytest.mark.parametrize("level", ["company", "organization"])
async def test_self_authority_rechecked_for_waiting_turn_after_explicit_off(
    level, client, db, main_run
):
    from app.exceptions import AppError
    from app.feature_settings import (
        AGENTS_ASYNC_SUBAGENTS,
        ASYNC_MAX_CONCURRENT,
        ASYNC_MAX_MINUTES,
        ASYNC_MAX_OPEN,
        effective_limit,
        with_feature,
    )
    from app.models.organization import Organization, Tenant
    from app.services.moldy_turns import dispatch, reject_turn

    ctx = unit_context(TEST_USER_ID)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    org = await db.get_one(Organization, ctx.org_id)
    assert [
        await effective_limit(db, key, ctx)
        for key in (ASYNC_MAX_CONCURRENT, ASYNC_MAX_OPEN, ASYNC_MAX_MINUTES)
    ] == [3, 20, 30]
    tenant.limits = {"concurrent_run_limit": 1}
    await db.commit()
    first = await client.post(WORK, json=main_run)
    assert first.status_code == 202 and first.json()["waiting_for"] == "serial"
    uid = UUID(first.json()["work_id"])
    scope = tenant if level == "company" else org
    scope.settings = with_feature(scope.settings, AGENTS_ASYNC_SUBAGENTS, False)
    await db.commit()
    with pytest.raises(AppError):
        await dispatch(db, ctx, uid)
    await db.rollback()
    await reject_turn(db, ctx, uid)
    assert (await client.get(f"{WORK}/{uid}")).json()["state"] == "failed"
    assert (
        await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
    ).status_code == 409
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 0
    await db.refresh(scope)
    scope.settings = with_feature(scope.settings, AGENTS_ASYNC_SUBAGENTS, None)
    await db.commit()
    assert (
        await client.post(WORK, json={**main_run, "request_id": str(uuid4())})
    ).status_code == 202


@pytest.mark.parametrize("rotate", [False, True])
async def test_update_uses_original_job_and_replays_without_another_instruction(
    db, client, main_run, monkeypatch, rotate
):
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.models.web_change_receipt import WebChangeReceipt

    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    view = (await client.post(WORK, json=main_run)).json()
    job = (await db.scalars(select(IndependentChatJob))).one()
    run = await db.get_one(ConversationRun, job.child_run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-update")
    await db.commit()
    path = f"{WORK}/{view['work_id']}/actions"
    body = {
        "action": "update",
        "action_id": str(uuid4()),
        "main": main_run["main"],
        "expected_revision": view["revision"],
        "step_id": view["steps"][0]["step_id"],
        "change_text": "표에 확인 날짜도 적어 주세요.",
    }
    assert (await client.post(path, json={**body, "input_ref": str(uuid4())})).status_code == 422
    assert (await client.post(path, json={**body, "step_id": str(uuid4())})).status_code == 404
    assert (await client.post(path, json={**body, "expected_revision": 99})).status_code == 409
    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    assert (await client.post(path, json=body)).status_code == 404
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    assert "update" in (await client.get(f"{WORK}/{view['work_id']}")).json()["allowed_actions"]
    if rotate:
        await rotate_after_start(db, client, main_run, path, body)
    first = await client.post(path, json=body)
    assert first.status_code == 200, first.text
    replay = await client.post(path, json=body)
    assert replay.status_code == 200 and replay.json() == first.json()
    assert first.json()["revision"] == view["revision"] + 1
    assert (await client.post(path, json={**body, "change_text": "다른 지시"})).status_code == 409
    assert (await client.post(path, json={**body, "action_id": str(uuid4())})).status_code == 409
    steer = (await db.scalars(select(ConversationRunSteer))).one()
    assert first.json()["receipt_id"] == str(steer.id)
    assert steer.run_id == job.child_run_id and steer.sender_task_id == job.id
    assert (await db.scalars(select(WebChangeReceipt))).one().steer_id == steer.id
    await db.refresh(run)
    assert run.status == "running" and not run.cancel_requested_at


@pytest.mark.parametrize("blocked", [True, False])
async def test_protected_change_is_atomic_and_saves_only_inspected_text(
    blocked, db, client, main_run, monkeypatch
):
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.models.web_change_receipt import WebChangeReceipt
    from app.schemas.conversation_gate import ConversationGateConfig
    from app.services import moldy_work_updates
    from app.services.moldy_work_target import changed
    from tests.test_conversation_gate_web_input_shapes import _publish_policy

    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    view = (await client.post(WORK, json=main_run)).json()
    uid = UUID(view["work_id"])
    job = (await db.scalars(select(IndependentChatJob))).one()
    run = await db.get_one(ConversationRun, job.child_run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-update")
    await db.commit()
    path = f"{WORK}/{uid}/actions"
    marker = "sample@example.invalid"
    body = {
        "action": "update",
        "action_id": str(uuid4()),
        "main": main_run["main"],
        "expected_revision": view["revision"],
        "step_id": view["steps"][0]["step_id"],
        "change_text": marker,
    }
    if blocked:
        await _publish_policy(
            db,
            ConversationGateConfig(
                web_mode="enforce", prohibit_original=True, on_detection="block"
            ),
        )
        rejected = await client.post(path, json=body)
        assert rejected.status_code == 422 and marker not in rejected.text
        assert rejected.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
        assert (await client.post(path, json={**body, "change_text": "safe"})).status_code == 404
    else:
        with monkeypatch.context() as patch:
            patch.setattr(moldy_work_updates, "work_detail", AsyncMock(side_effect=changed()))
            failed = await client.post(path, json=body)
            assert failed.status_code == 409, failed.text
    await db.rollback()
    assert (await db.get_one(MoldyWork, uid)).revision == view["revision"]
    for model in (ConversationRunSteer, WebChangeReceipt):
        assert await db.scalar(select(func.count()).select_from(model)) == 0
    if blocked:
        return
    accepted = await client.post(path, json=body)
    assert accepted.status_code == 200 and marker not in accepted.text
    assert (
        await client.post(path, json={**body, "change_text": "other@example.invalid"})
    ).status_code == 409
    steer = (await db.scalars(select(ConversationRunSteer))).one()
    assert marker not in steer.text and "[이메일]" in steer.text


async def test_update_requires_exact_owned_input_reference(db, client, main_run, monkeypatch):
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    view = (await client.post(WORK, json=main_run)).json()
    path = f"{WORK}/{view['work_id']}/actions"
    rid = UUID(main_run["typed_args"]["instruction_ref"])
    source = (
        await db.scalars(select(ConversationRunInput).where(ConversationRunInput.run_id == rid))
    ).one()
    ref = {"run_id": str(rid), "input_id": str(source.id), "revision": source.revision}
    body = {
        "action": "update",
        "action_id": str(uuid4()),
        "main": main_run["main"],
        "expected_revision": view["revision"],
        "step_id": view["steps"][0]["step_id"],
        "input_ref": ref,
    }
    assert (await client.post(path, json={**body, "change_text": "x"})).status_code == 422
    for override, status in [
        ({"run_id": str(uuid4())}, 404),
        ({"revision": ref["revision"] + 1}, 409),
        ({"input_id": str(uuid4())}, 409),
    ]:
        assert (
            await client.post(path, json={**body, "input_ref": {**ref, **override}})
        ).status_code == status
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text


async def rotate_after_start(db, client, main_run, path, body):
    from tests.test_moldy_handover import follow

    old = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    old.metadata_json = {**old.metadata_json, "moldy_context_policy": "old"}
    await db.commit()
    response = await client.post(SESSIONS, json=follow(main_run))
    assert response.status_code == 200, response.text
    data = response.json()
    assert (await client.post(path, json=body)).status_code == 409
    body["main"] = {key: data[key] for key in main_run["main"]}


@pytest.mark.parametrize("cap", [1, 3])
async def test_emergency_stop_blocks_self_before_reservation(
    db, client, main_run, cap, monkeypatch
):
    from datetime import UTC, datetime

    from app.models.emergency_stop import EmergencyStop
    from app.models.organization import Tenant
    from app.models.spend_event import SpendEvent

    ctx = unit_context(TEST_USER_ID)
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    tenant.limits = {"concurrent_run_limit": cap}
    agent = (await db.scalars(select(Agent))).one()
    db.add(
        EmergencyStop(
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            scope_type="agent",
            scope_id=agent.id,
            scope_name="몰디",
            reason="moldy-eg-e",
            status="active",
            stopped_at=datetime.now(UTC),
        )
    )
    await db.commit()
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)

    async def totals():
        return [
            await db.scalar(select(func.count()).select_from(t))
            for t in (
                MoldyWork,
                MoldyStep,
                IndependentChatJob,
                ConversationRun,
                ConversationRunInput,
                SpendEvent,
            )
        ]

    before = await totals()
    refused = await client.post(WORK, json=main_run)
    assert (
        refused.status_code == 409 and refused.json()["error"]["code"] == "agent_emergency_stopped"
    ), refused.text
    assert await totals() == before
    launch.assert_not_awaited()


@pytest.mark.parametrize("visible", ["담당자 [EMAIL]에게 보낼 자료", None])
async def test_work_titles_follow_checked_job_projection(
    db: AsyncSession,
    client: AsyncClient,
    main_run: dict,
    monkeypatch: pytest.MonkeyPatch,
    visible: str | None,
) -> None:
    from app.conversation_gate.metadata import VisibleTitles

    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    first = await client.post(WORK, json=main_run)
    assert first.status_code == 201
    job = (await db.scalars(select(IndependentChatJob))).one()
    original = await db.get_one(Conversation, job.child_conversation_id)
    raw = "담당자 review@example.invalid에게 보낼 자료"
    original.title = raw
    await db.commit()
    saved = VisibleTitles.title

    async def project(titles: VisibleTitles, title: str | None) -> str | None:
        if title == raw:
            return visible
        return await saved(titles, title)

    monkeypatch.setattr(VisibleTitles, "title", project)
    wid = first.json()["work_id"]
    listing = await client.get(WORK)
    detail = await client.get(f"{WORK}/{wid}")
    assert listing.status_code == detail.status_code == 200
    assert "review@example.invalid" not in listing.text + detail.text
    rows = listing.json()["items"]
    assert len(rows) == 1 and rows[0]["work_id"] == wid
    for row in (rows[0], detail.json()):
        assert row["task_title"] == visible
        assert row["created_at"] and row["created_at"] == first.json()["created_at"]
        assert row["allowed_actions"] == first.json()["allowed_actions"]
