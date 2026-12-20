from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select

from app.agent_runtime.moldy_platform import Boundary
from app.async_tasks.results import deliver_result
from app.chat_recovery.fence import claim_run_owner
from app.models.conversation_run import ConversationRun
from app.models.moldy import MoldyContext, MoldyDelivery, MoldyOutbox
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.chat_notification_outbox import drain_chat_notification_outbox
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.independent_job_notifications import project_job_terminal
from app.services.moldy_platform import read
from tests.feature_setting_helpers import enable_company_work_notifications
from tests.test_conversation_inbox import OWNER
from tests.test_dashboard_analytics import BASE, grant
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_compaction_accounting import settle_twice
from tests.test_moldy_handover import follow
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import HOME, SESSIONS


async def running(db, run):
    worker = "moldy-eg-1a-handover"
    await transition_run(db, run, "running", worker_instance_id=worker)
    assert claim_run_owner(run, worker).contract_version == 1
    await db.commit()


async def pressure(db, job, *, conversation_id=None):
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation_id or job.parent_conversation_id,
            root_agent_id=job.parent_agent_id,
            context=OWNER,
            source="chat",
            input_preview="긴 대화 확인",
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await running(db, run)
    assert await read(db, run, Boundary(0, (), overflow=True))
    await transition_run(db, run, "failed")
    await db.commit()


async def rotate(db, http, source):
    before = await effects(db)
    assert (await http.get(HOME)).json()["handover_required"]
    req = follow(source)
    opened = await http.post(SESSIONS, json=req)
    assert opened.status_code == 200, opened.text
    data = opened.json()
    assert (await http.post(SESSIONS, json=req)).json() == data
    assert (await http.post(SESSIONS, json={**req, "request_id": str(uuid4())})).status_code == 409
    main = source["main"]
    assert data["main_conversation_id"] == main["main_conversation_id"]
    assert data["main_generation"] == main["main_generation"]
    assert data["context_revision"] == main["context_revision"] + 1
    assert data["execution_conversation_id"] != source["conversation_id"]
    assert (await http.get(HOME)).json()["execution_conversation_id"] == data[
        "execution_conversation_id"
    ]
    active = (await db.scalars(select(MoldyContext).filter_by(active=True, purpose="main"))).one()
    assert active.execution_conversation_id == UUID(data["execution_conversation_id"])
    assert await effects(db) == before
    return {
        "conversation_id": data["execution_conversation_id"],
        "main": {k: data[k] for k in main},
    }


async def begin_work(db, client, main_run, monkeypatch):
    from unittest.mock import AsyncMock

    from app.config import settings
    from app.models.independent_chat_job import IndependentChatJob

    enable_company_work_notifications(monkeypatch)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    start = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", start)
    await grant(db, role="admin")
    created = await client.post(WORK, json=main_run)
    assert created.status_code == 201, created.text
    view = created.json()
    assert (await client.post(WORK, json=main_run)).json() == view
    start.assert_awaited_once()
    job = (await db.scalars(select(IndependentChatJob))).one()
    child = await db.get_one(ConversationRun, job.child_run_id)
    worker = "moldy-eg-1a-child"
    await transition_run(db, child, "running", worker_instance_id=worker)
    fence = claim_run_owner(child, worker)
    assert fence.run_id == job.child_run_id and fence.worker_instance_id == worker
    await db.commit()
    return job, child, view


async def finish(db, child, configured):
    await transition_run(db, child, "completed")
    await db.commit()
    await settle_twice(db, child, configured, 25)
    for _ in range(2):
        await project_job_terminal(db, child)
        await db.commit()


async def check_costs(client, job, tokens):
    personal = (await client.get("/api/usage/summary?period=7d")).json()
    assert personal["total_tokens"] == tokens
    assert Decimal(str(personal["estimated_cost_usd"])) == Decimal(tokens) / 100
    expected = [] if job.child_agent_id == job.parent_agent_id else [(str(job.child_agent_id), 25)]
    assert [(r["agent_id"], r["total_tokens"]) for r in personal["by_agent"]] == expected
    org = (await client.get(f"/api/orgs/{OWNER.org_id}/usage")).json()
    assert org["total_tokens_in"] + org["total_tokens_out"] == tokens
    assert org["request_count"] == (1 if tokens == 25 else 2)
    overview = (await client.get(f"{BASE}/overview?scope=org")).json()
    assert overview["active"] == overview["started"] == 0
    assert Decimal(overview["billing"]["amount"]) == Decimal(tokens) / 100


async def transmit(db, client, job, child):
    before = await effects(db)
    receipt = await deliver_result(db, job, OWNER)
    await db.commit()
    await db.refresh(job)
    assert await deliver_result(db, job, OWNER) is None
    assert await drain_chat_notification_outbox(db, tenant_id=OWNER.tenant_id) == 1
    await db.commit()
    [view] = (await client.get(WORK)).json()["items"]
    home = (await client.get(HOME)).json()
    [notification] = (await client.get("/api/notifications")).json()["items"]
    assert notification["target"]["accessible"]
    await check_costs(client, job, 25)
    assert view["steps"][0]["original_run_id"] == str(job.parent_run_id)
    assert view["state"] == "completed"
    assert view["result_refs"] == [str(child.id)] and home["unread_work_count"] == 1
    assert view["summary_state"] == "waiting"
    assert receipt and receipt.input and receipt.input.sender_task_id == job.id
    assert receipt.input.conversation_id == UUID(home["execution_conversation_id"])
    assert await effects(db) == {
        **before,
        "conversation_run_inputs": before["conversation_run_inputs"] + 1,
    }
    assert (
        await db.scalars(select(MoldyDelivery.destination_ref))
    ).one() == receipt.input.conversation_id
    assert (
        await db.scalars(select(MoldyOutbox.source_ref).filter_by(kind="task.result"))
    ).one() == child.id
    return view, receipt.input, notification


async def checked_answer(db, job, row):
    from typing import cast
    from unittest.mock import AsyncMock, patch

    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.base import ChannelVersions, CheckpointMetadata, empty_checkpoint
    from langgraph.checkpoint.memory import InMemorySaver

    from app.services.moldy_results import result_payload, verify_admission
    from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

    store = InMemorySaver()
    target = "가상 자료 481 조사 보고"
    decoy = "다른 실행 자료 329"
    assert target not in str(row.input_payload)
    assert row.sender_run_id == job.child_run_id
    for i, (rid, content) in enumerate([(job.child_run_id, target), (uuid4(), decoy)], 1):
        saved = empty_checkpoint()
        version: ChannelVersions = {"messages": i}
        saved["channel_values"] = {"messages": [AIMessage(content=content)]}
        saved["channel_versions"] = version
        await store.aput(
            {"configurable": {"thread_id": str(job.child_conversation_id), "checkpoint_ns": ""}},
            saved,
            cast(
                CheckpointMetadata,
                {"moldy_run_id": str(rid), CHECKPOINT_TENANT_KEY: str(OWNER.tenant_id)},
            ),
            version,
        )
    with patch(
        "app.agent_runtime.conversation_checkpointer.conversation_checkpointer",
        AsyncMock(return_value=store),
    ):
        await verify_admission(db, OWNER, row)
        payload = await result_payload(db, OWNER, row)
    assert target in str(payload) and decoy not in str(payload)


async def summarize_once(db, client, job, row, configured):
    claim = await claim_next_input(db, context=OWNER, conversation_id=row.conversation_id)
    assert claim and claim.input.id == row.id
    assert (claim.run.metadata_json or {})["moldy_result_notice"] == str(row.id)
    await checked_answer(db, job, row)
    await running(db, claim.run)
    await transition_run(db, claim.run, "completed")
    await db.commit()
    await settle_twice(db, claim.run, configured, 9)
    assert not await claim_next_input(db, context=OWNER, conversation_id=row.conversation_id)
    await db.commit()
    await check_costs(client, job, 34)
    return claim.run


async def unlink(db, job):
    from sqlalchemy import delete

    from app.models.agent_subagent import AgentSubAgentLink

    result = await db.execute(
        delete(AgentSubAgentLink).where(
            AgentSubAgentLink.parent_agent_id == job.parent_agent_id,
            AgentSubAgentLink.sub_agent_id == job.child_agent_id,
        )
    )
    assert result.rowcount == 1
    await db.commit()
