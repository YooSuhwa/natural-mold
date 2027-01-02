from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import ToolMessage
from sqlalchemy import func, select

from app.async_tasks import results
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyContext, MoldyDelivery, MoldyOutbox
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


@pytest.fixture
async def ended(db, client, main_run, monkeypatch, request):
    if hasattr(request, "param"):
        from app.schemas.conversation_gate import ConversationGateConfig
        from tests.test_conversation_gate_web_input_shapes import _publish_policy

        await _publish_policy(
            db,
            ConversationGateConfig(
                web_mode=request.param, prohibit_original=request.param != "off"
            ),
        )

    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    res = await client.post(WORK, json=main_run)
    assert res.status_code == 201, res.text
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.origin == "user" and job.result_owed and job.notify_parent
    child = await db.get_one(ConversationRun, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="moldy-eg-e-return")
    await transition_run(db, child, "completed")
    await db.commit()
    return job


@pytest.mark.parametrize("state", ["idle", "running", "interrupted"])
async def test_main_summary_waits_for_separate_turn(db, ended, monkeypatch, state):
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution

    ctx = unit_context(TEST_USER_ID)
    parent = ended.parent_conversation_id
    answer = AsyncMock(return_value="지표 481 " + "가" * 9000 + "private-tail")
    monkeypatch.setattr(results, "task_answer", answer)
    if state != "idle":
        started = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=parent,
                root_agent_id=ended.parent_agent_id,
                context=ctx,
                source="chat",
                input_preview="다른 질문",
            ),
        )
        busy = await db.get_one(ConversationRun, started.run_id)
        await transition_run(db, busy, "running", worker_instance_id="moldy-eg-e-chat")
        if state == "interrupted":
            await transition_run(db, busy, "interrupted", interrupt_id="approval")
        await db.commit()
    receipt = await results.deliver_result(db, ended, ctx)
    assert receipt and receipt.placement == "next_run" and receipt.input
    row = receipt.input
    assert row.priority < 0 and row.source == "subagent_result" and row.sender_task_id == ended.id
    assert "지표" not in str(row.input_payload)
    answer.assert_not_awaited()
    await db.commit()
    assert await results.deliver_result(db, ended, ctx) is None
    assert await db.scalar(select(func.count()).select_from(ConversationRunSteer)) == 0
    assert (
        await db.scalar(
            select(func.count()).select_from(MoldyOutbox).where(MoldyOutbox.kind == "task.result")
        )
        == 1
    )
    delivered = (await db.scalars(select(MoldyDelivery))).one()
    assert delivered.receipt == row.id and not delivered.read_at
    if state != "idle":
        assert await claim_next_input(db, conversation_id=parent, context=ctx) is None
        if state == "interrupted":
            assert row.status == "pending"
            return
        await transition_run(db, busy, "completed")
        await db.commit()
    claimed = await claim_next_input(db, conversation_id=parent, context=ctx)
    assert claimed
    assert row.run_id is not None
    from app.services.moldy_results import result_payload

    text = str(await result_payload(db, ctx, row))
    assert "지표 481" in text and "private-tail" not in text and len(text) < 2400
    assert not delivered.read_at


@pytest.mark.parametrize("change", ["off", "revision", "generation"])
async def test_stale_result_never_reaches_parent(db, ended, change, monkeypatch):
    ctx = unit_context(TEST_USER_ID)
    if change == "off":
        monkeypatch.setattr(settings, "independent_chat_jobs_enabled", False)
    else:
        target = (await db.scalars(select(MoldyContext))).one()
        if change == "revision":
            target.context_revision += 1
        else:
            target.main_generation += 1
        await db.commit()
    assert await results.deliver_result(db, ended, ctx) is None
    assert (
        await db.scalar(
            select(ConversationRunInput.id).where(
                ConversationRunInput.sender_task_id == ended.id,
                ConversationRunInput.source == "subagent_result",
            )
        )
        is None
    )


async def test_failure_before_receipt_retries_without_child_reexecution(db, ended):
    ctx = unit_context(TEST_USER_ID)
    first = await results.deliver_result(db, ended, ctx)
    assert first
    job_id = ended.id
    await db.rollback()
    job = await db.get_one(IndependentChatJob, job_id)
    assert job.result_owed and await results.deliver_result(db, job, ctx)
    await db.commit()
    assert not job.result_owed
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 2
    assert await db.scalar(select(func.count()).select_from(MoldyDelivery)) == 1


@pytest.mark.parametrize("ended", ["off", "enforce"], indirect=True)
async def test_delivery_failure_preserves_original_artifact_revisions(db, ended, monkeypatch):
    from hashlib import sha256
    from uuid import uuid4

    from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
    from app.services import moldy_results

    ctx = unit_context(TEST_USER_ID)
    child, task = ended.child_run_id, ended.id
    artifact = ConversationArtifact(
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        tenant_id=ctx.tenant_id,
        agent_id=ended.child_agent_id,
        conversation_id=ended.child_conversation_id,
        assistant_msg_id=str(uuid4()),
        logical_path="research.txt",
        display_name="연구 기록.txt",
        mime_type="text/plain",
        artifact_kind="document",
        size_bytes=3,
        sha256=sha256(b"new").hexdigest(),
        status="ready",
    )
    db.add(artifact)
    await db.flush()
    versions = [
        ArtifactVersion(
            artifact_id=artifact.id,
            version_number=i,
            object_key=str(uuid4()),
            original_filename="research.txt",
            size_bytes=len(content),
            sha256=sha256(content).hexdigest(),
        )
        for i, content in enumerate((b"old", b"new"), 1)
    ]
    db.add_all(versions)
    await db.flush()
    artifact.current_version_id = versions[-1].id
    await db.commit()

    async def snapshot():
        return (
            await db.execute(
                select(
                    ConversationArtifact.id,
                    ConversationArtifact.conversation_id,
                    ConversationArtifact.current_version_id,
                    ArtifactVersion.id,
                    ArtifactVersion.version_number,
                    ArtifactVersion.sha256,
                    ArtifactVersion.object_key,
                )
                .join(ArtifactVersion, ArtifactVersion.artifact_id == ConversationArtifact.id)
                .order_by(ArtifactVersion.version_number)
            )
        ).all()

    before = await snapshot()
    assert len(before) == 2 and before[-1].current_version_id == versions[-1].id
    record = moldy_results.record

    async def lose_receipt(*args):
        await record(*args)
        raise ConnectionError("result receipt lost")

    with monkeypatch.context() as patch:
        patch.setattr(moldy_results, "record", lose_receipt)
        with pytest.raises(ConnectionError, match="result receipt lost"):
            await results.deliver_result(db, ended, ctx)
        await db.rollback()

    assert not await db.scalar(select(MoldyDelivery.id))
    assert await snapshot() == before
    pending = await db.get_one(IndependentChatJob, task)
    assert pending.result_owed and pending.child_run_id == child
    retry = await results.deliver_result(db, pending, ctx)
    assert retry and retry.created and retry.input
    await db.commit()
    assert await results.deliver_result(db, pending, ctx) is None
    assert pending.result_delivered_run_id == child and not pending.result_owed
    assert retry.input.sender_run_id == child and retry.input.sender_task_id == task
    assert await snapshot() == before
    assert await db.scalar(select(func.count()).select_from(IndependentChatJob)) == 1
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 2
    assert (await db.scalars(select(MoldyDelivery.receipt))).all() == [retry.input.id]


async def test_result_receipt_read_is_explicit_scoped_and_idempotent(db, client, ended, main_run):
    from uuid import uuid4

    ctx = unit_context(TEST_USER_ID)
    receipt = await results.deliver_result(db, ended, ctx)
    assert receipt and receipt.input
    assert receipt.input.delivery_key == f"{ended.id}:{ended.child_run_id}:success"
    await db.commit()
    assert (await client.get("/api/moldy/home")).json()["unread_work_count"] == 1
    work = (await client.get(WORK)).json()["items"][0]
    assert work["result_refs"] == [str(ended.child_run_id)]
    assert work["read_at"] is None and work["summary_state"] == "waiting"
    assert work["allowed_actions"] == ["mark_read"]
    path = WORK + "/" + work["work_id"]
    assert (await client.get(path)).json() == work
    action = {
        "action": "mark_read",
        "action_id": str(uuid4()),
        "step_id": work["steps"][0]["step_id"],
        "main": main_run["main"],
        "expected_revision": work["revision"],
    }
    assert (
        await client.post(
            path + "/actions", json={**action, "expected_revision": work["revision"] - 1}
        )
    ).status_code == 409
    response = await client.post(path + "/actions", json=action)
    assert response.status_code == 200, response.text
    assert response.json()["read_at"] and not response.json()["allowed_actions"]
    assert (await client.post(path + "/actions", json=action)).json() == response.json()
    assert (await client.get(path)).json() == response.json()
    assert (await client.get("/api/moldy/home")).json()["unread_work_count"] == 0
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 2


@pytest.mark.parametrize("stage", ["answer", "config", "stable"])
async def test_launch_rechecks_result_generation_after_each_async_read(
    db, ended, monkeypatch, stage
):
    from types import SimpleNamespace

    from app.services import conversation_run_queue_worker as worker
    from app.services.conversation_run_queue_launch import launch_claimed_input_here
    from tests.conftest import TestSession

    ctx = unit_context(TEST_USER_ID)
    receipt = await results.deliver_result(db, ended, ctx)
    await db.commit()
    assert receipt and receipt.input
    input_id = receipt.input.id
    claimed = await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=ctx)
    assert claimed
    await db.commit()
    await db.refresh(receipt.input)
    run_id = receipt.input.run_id
    await db.commit()

    async def invalidate():
        async with TestSession() as writer:
            target = (await writer.scalars(select(MoldyContext))).one()
            target.main_generation += 1
            await writer.commit()

    async def answer(*args, **kwargs):
        if stage == "answer":
            await invalidate()
        return "조사 자료"

    async def config(*args, **kwargs):
        if stage == "config":
            await invalidate()
        return SimpleNamespace(runtime_profile="standard", run_path="chat")

    start = AsyncMock()
    resolve = AsyncMock(side_effect=config)
    monkeypatch.setattr(results, "task_answer", answer)
    monkeypatch.setattr(worker, "resolve_agent_context", resolve)
    monkeypatch.setattr(worker, "start_conversation_run", start)
    monkeypatch.setattr(worker, "async_session", TestSession)
    await launch_claimed_input_here(input_id, expected_run_id=run_id)
    assert resolve.await_count == int(stage != "answer")
    if stage == "stable":
        start.assert_awaited_once()
        assert start.await_args is not None
        assert "조사 자료" in str(start.await_args.kwargs["input_payload"])
    else:
        await launch_claimed_input_here(input_id, expected_run_id=run_id)
        start.assert_not_awaited()


@pytest.mark.parametrize(
    ("ended", "original"),
    [("off", "new"), ("enforce", "new"), ("enforce", "old"), ("enforce", "tampered")],
    indirect=["ended"],
)
async def test_return_worker_delivery_has_matching_admission(db, ended, monkeypatch, original):
    import asyncio
    from types import SimpleNamespace

    from app.conversation_gate.policy import compatibility_version, current_web_ingress_policy
    from app.conversation_runs.jobs import RUN_JOB, enqueue_run, protected_job_type
    from app.guardrails.pinning import admission_policy_for_input
    from app.jobs.worker import Worker
    from app.services import conversation_run_queue_worker as worker
    from tests.conftest import TestSession

    ctx = unit_context(TEST_USER_ID)
    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    receipt = await results.deliver_result(db, ended, ctx)
    assert receipt and receipt.input
    row = receipt.input
    if original != "new":
        row.admission_policy_snapshot = None
        row.admission_inspection_status = "not_required"
        row.admission_policy_version = compatibility_version(ctx.tenant_id)
        row.admission_detector_version = None
        if original == "tampered":
            row.input_payload = {
                "messages": [{"role": "user", "content": "새 입력", "id": str(row.id)}]
            }
    await db.commit()
    if original == "tampered":
        assert not await claim_next_input(
            db, conversation_id=ended.parent_conversation_id, context=ctx
        )
        await db.refresh(row)
        assert (
            row.status == "canceled"
            and row.run_id is None
            and row.admission_policy_snapshot is None
        )
        return
    assert await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=ctx)
    await db.refresh(row)
    assert row.run_id
    result_run = await db.get_one(ConversationRun, row.run_id)
    assert result_run.execution_contract_version == 1
    assert row.execution_request_id
    assert result_run.metadata_json["inbox_source"] == "subagent_result"
    assert result_run.metadata_json["moldy_result_notice"] == str(row.id)
    assert "moldy_platform_read" not in result_run.metadata_json
    job = await enqueue_run(db, ctx, run_id=row.run_id, input_id=row.id)
    assert job.type == (
        RUN_JOB if policy.mode == "off" else protected_job_type(policy.detector_version)
    )
    assert admission_policy_for_input(row, ctx) == policy
    await db.commit()

    async def finish(**options):
        async with TestSession() as writes:
            run = await writes.get_one(ConversationRun, options["run_id"])
            await transition_run(writes, run, "running", worker_instance_id="moldy-eg-e-return")
            from app.chat_recovery.fence import (
                ExecutionPermissionChanged,
                authorize_boundary,
                claim_run_owner,
            )

            fence = claim_run_owner(run, "moldy-eg-e-return")
            assert fence.result_notice == str(row.id)
            await writes.flush()
            await authorize_boundary(writes, fence, "model")
            await authorize_boundary(writes, fence, "publish")
            with pytest.raises(ExecutionPermissionChanged):
                await authorize_boundary(writes, fence, "send")
            await transition_run(writes, run, "completed")
            await writes.commit()

    start = AsyncMock(side_effect=finish)
    monkeypatch.setattr(results, "task_answer", AsyncMock(return_value="조사 자료"))
    monkeypatch.setattr(
        worker,
        "resolve_agent_context",
        AsyncMock(return_value=SimpleNamespace(runtime_profile="standard", run_path="chat")),
    )
    monkeypatch.setattr(worker, "start_conversation_run", start)
    monkeypatch.setattr(worker, "async_session", TestSession)
    background = Worker(
        worker_id="moldy-eg-e-return", concurrency=1, maker=TestSession, types=(job.type,)
    )
    await background.run_once()
    await asyncio.wait_for(background.drain(), timeout=10)
    await db.refresh(job)
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    start.assert_awaited_once()
    assert start.await_args and "조사 자료" in str(start.await_args.kwargs["input_payload"])


async def test_a_result_keeps_the_time_zone_of_the_last_question(db, ended):
    ctx = unit_context(TEST_USER_ID)
    asked = await db.get_one(ConversationRun, ended.parent_run_id)
    dates = [*asked.metadata_json["basic_tools_v2"]]
    dates[2] = "America/New_York"
    asked.metadata_json = {**asked.metadata_json, "basic_tools_v2": dates}
    receipt = await results.deliver_result(db, ended, ctx)
    await db.commit()
    assert receipt and receipt.input
    claimed = await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=ctx)
    assert claimed and claimed.run.execution_contract_version == 1
    assert claimed.run.metadata_json
    assert claimed.run.metadata_json["basic_tools_v2"][2:] == ["America/New_York", True]


async def test_result_has_no_dispatch_when_contract_disabled(db, ended, monkeypatch):
    ctx = unit_context(TEST_USER_ID)
    receipt = await results.deliver_result(db, ended, ctx)
    await db.commit()
    assert receipt and receipt.input
    monkeypatch.setattr(settings, "execution_contract_mode", "off")
    assert not await claim_next_input(db, conversation_id=ended.parent_conversation_id, context=ctx)
    await db.refresh(receipt.input)
    assert receipt.input.status == "canceled" and not receipt.input.execution_request_id
    assert not receipt.input.run_id


async def test_summary_cannot_call_tools_even_if_the_model_attempts_one(monkeypatch):
    from unittest.mock import MagicMock

    from app.agent_runtime import recovery_tool_middleware as module
    from app.agent_runtime.moldy_refused_calls import RESULT_TURN
    from app.chat_recovery.fence import run_fence_scope

    fence = MagicMock(result_notice="notice", main_view=None)
    monkeypatch.setattr(module, "_require_owner", AsyncMock())
    mw = module.RecoveryToolMiddleware()
    handler = AsyncMock()
    request = MagicMock()
    with run_fence_scope(fence):
        await mw.awrap_model_call(request, handler)
        request.override.assert_called_once_with(tools=[], tool_choice=None)
        handler.assert_awaited_once_with(request.override.return_value)
        tools = AsyncMock()
        request.tool_call = {"name": "write_file", "id": "call", "args": {}}
        answer = await mw.awrap_tool_call(request, tools)
        assert isinstance(answer, ToolMessage)
        assert (answer.status, answer.content) == ("error", RESULT_TURN)
        tools.assert_not_awaited()
