"""D08–D10. A long main conversation and one metered delegation survive restoration."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, CheckpointMetadata, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_budget import MainHistory, cap, estimate
from app.agent_runtime.moldy_platform import tool
from app.async_tasks.results import deliver_result
from app.auth.password import hash_password
from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
from app.feature_settings import CHAT_PAST_CONVERSATIONS, with_feature
from app.hooks.base import ModelCharge
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyContext, MoldySummary
from app.models.organization import Organization, OrganizationMember, OrganizationRoleGrant
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.chat_notification_outbox import drain_chat_notification_outbox
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.independent_job_notifications import project_job_terminal
from app.services.moldy_platform import read
from app.services.spend_events import pending
from app.services.spend_flush import write_daily_spend
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from tests.agent_runtime.test_moldy_budget import prompt
from tests.conftest import TestSession
from tests.feature_setting_helpers import enable_company_work_notifications
from tests.test_conversation_inbox import OWNER
from tests.test_conversation_run_metrics_service import _snapshot
from tests.test_dashboard_analytics import BASE, grant
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_result_rules import _require_email_guard
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import HOME
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_summary_accounting import initial as initial
from tests.test_moldy_summary_accounting import main_run as main_run
from tests.test_returned_turns import TEXT, config

EMAIL = "synthetic@example.invalid"


async def settle_twice(db: AsyncSession, run: ConversationRun, model: UUID, tokens: int) -> None:
    event = ModelCharge(
        event_id=uuid4(), tokens_in=tokens - 1, tokens_out=1, cost_usd=tokens / 100, model_id=model
    )
    snapshot = replace(
        _snapshot(),
        terminal_state="completed",
        prompt_tokens=tokens - 1,
        completion_tokens=1,
        estimated_cost=tokens / 100,
        model_charges=(event,),
    )
    for _ in range(2):
        await persist_run_metrics_and_usage(db, run=run, snapshot=snapshot, model_name="scripted")
        await db.commit()
    entries = await pending(OWNER.tenant_id, TestSession, 10)
    assert [entry.event_id for entry in entries] == [event.event_id]
    for _ in range(2):
        await write_daily_spend(db, entries)
        await db.commit()
    linked = (
        select(SpendEvent.event_id)
        .join(TokenUsage, TokenUsage.id == SpendEvent.usage_id)
        .where(TokenUsage.run_id == run.id, SpendEvent.settled_at.is_not(None))
    )
    assert (await db.scalars(linked)).one() == event.event_id


async def compress_followup(
    db: AsyncSession,
    cid: UUID,
    agent_id: UUID,
    save: Callable[[UUID], Awaitable[None]],
    history: list[HumanMessage | AIMessage],
    index: int,
) -> int:
    question = HumanMessage(content=f"후속 질문 {index}", id=f"followup-{index}")
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=cid,
            root_agent_id=agent_id,
            context=OWNER,
            source="chat",
            input_preview=question.text,
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-1a-first")
    fence = claim_run_owner(run, "moldy-eg-1a-first")
    await db.commit()
    assert fence.contract_version == 1
    if index == 5:
        previous = fence
        fence = claim_run_owner(run, "moldy-eg-1a-replacement")
        await db.commit()
        with run_fence_scope(previous), pytest.raises(RunOwnershipLost):
            await tool(read).ainvoke({"kind": "active_work"})
    history.append(question)
    before = await effects(db)
    source = prompt(list(history), limit=4500).override(tools=[tool(read)])

    async def inspect(request: ModelRequest) -> ModelRequest:
        return request

    with run_fence_scope(fence):
        fitted = await MainHistory().awrap_model_call(source, inspect)
    assert fitted.messages[-1] == question
    assert len(fitted.messages) < len(history) and estimate(fitted) < cap(source) * 0.9
    assert source.messages == history
    assert "주제 발췌" in fitted.messages[0].text
    assert await effects(db) == before
    rows = (
        await db.scalars(
            select(MoldySummary)
            .where(MoldySummary.status == "ready")
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(rows) == 1 and rows[0].source_refs
    assert rows[0].payload["cutoff"] > 0
    assert all(key not in str(rows[0].payload) for key in (TEXT, EMAIL))
    through = rows[0].through_seq
    history.append(AIMessage(content=f"응답 {index} " + "연구 범위 " * 125, id=f"answer-{index}"))
    await save(run.id)
    await transition_run(db, run, "completed")
    await db.commit()
    return through


@pytest.mark.parametrize("main_run", [True], indirect=True)
async def test_reopening_compressed_main_preserves_charges_and_rechecks_access(
    db: AsyncSession,
    client: AsyncClient,
    raw_client: AsyncClient,
    main_run: dict,
    configured: UUID,
    ended: IndependentChatJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    role = await grant(db, role="admin")
    assert isinstance(role, OrganizationRoleGrant)
    cid = ended.parent_conversation_id
    enable_company_work_notifications(monkeypatch)
    monkeypatch.setattr("app.conversation_gate.ingress.INSPECTION_TIMEOUT_SECONDS", 30)
    child = await db.get_one(ConversationRun, ended.child_run_id)
    for _ in range(2):
        await project_job_terminal(db, child)
        await db.commit()
    original = await effects(db)
    receipt = await deliver_result(db, ended, OWNER)
    assert receipt and receipt.input and receipt.input.source == "subagent_result"
    assert receipt.input.sender_run_id == child.id
    await db.commit()
    assert await drain_chat_notification_outbox(db, tenant_id=OWNER.tenant_id) == 1
    await db.commit()
    claim = await claim_next_input(db, conversation_id=cid, context=OWNER)
    assert claim and claim.run.execution_contract_version == 1
    summary = claim.run
    assert summary.metadata_json
    assert summary.metadata_json["moldy_result_notice"] == str(receipt.input.id)
    await transition_run(db, summary, "running", worker_instance_id="moldy-eg-1a-summary")
    claim_run_owner(summary, "moldy-eg-1a-summary")
    await transition_run(db, summary, "completed")
    await db.commit()
    await settle_twice(db, child, configured, 25)
    await settle_twice(db, summary, configured, 9)
    start = await effects(db)
    expected = original.copy()
    for table in ("conversation_runs", "conversation_run_inputs"):
        expected[table] += 1
    for table in ("spend_events", "token_usages"):
        expected[table] += 2
    assert start == expected
    await ledger(client, ended)
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    checkpoint: RunnableConfig = {"configurable": {"thread_id": str(cid), "checkpoint_ns": ""}}
    history: list[HumanMessage | AIMessage] = []

    async def save(run_id: UUID) -> None:
        nonlocal checkpoint
        version: ChannelVersions = {"messages": len(history)}
        value = empty_checkpoint()
        value["channel_values"] = {"messages": list(history)}
        value["channel_versions"] = version
        checkpoint = await saver.aput(
            checkpoint,
            value,
            cast(
                CheckpointMetadata,
                {"moldy_run_id": str(run_id), CHECKPOINT_TENANT_KEY: str(OWNER.tenant_id)},
            ),
            version,
        )

    for i in range(16):
        history.extend(
            [
                HumanMessage(content=f"원래 질문 {i}", id=f"question-{i}"),
                AIMessage(content="기초 자료 " * 125, id=f"seed-{i}"),
            ]
        )
    await save(ended.parent_run_id)
    history.extend(
        [
            HumanMessage(content="업무 자료가 도착했습니다.", id=str(receipt.input.id)),
            AIMessage(content=TEXT + " " + EMAIL, id="delegation-summary"),
        ]
    )
    await save(summary.id)
    view = (await client.get(WORK)).json()["items"][0]
    assert view["summary_state"] == "completed" and view["result_refs"] == [str(ended.child_run_id)]
    through = []
    for i in range(10):
        through.append(await compress_followup(db, cid, ended.parent_agent_id, save, history, i))
    assert len(set(through)) == 10 and through == sorted(through)
    assert await effects(db) == {**start, "conversation_runs": start["conversation_runs"] + 10}
    assert len((await db.scalars(select(MoldySummary.id))).all()) == 10
    saved = await saver.aget_tuple(checkpoint)
    assert saved and saved.checkpoint["channel_values"]["messages"] == history
    assert len(history) == 54
    baseline = await effects(db)
    await restore(db, raw_client, ended, role, view, main_run["main"], summary.id, receipt.input.id)
    assert await effects(db) == baseline
    active = (
        await db.scalars(
            select(MoldyContext).where(MoldyContext.active, MoldyContext.purpose == "main")
        )
    ).one()
    assert active.execution_conversation_id == active.main_conversation_id == cid
    assert active.context_revision == main_run["main"]["context_revision"]


async def ledger(client: AsyncClient, job: IndependentChatJob) -> str:
    personal = (await client.get("/api/usage/summary?period=7d")).json()
    assert personal["total_tokens"] == 34
    assert Decimal(str(personal["estimated_cost_usd"])) == Decimal("0.34")
    assert [(row["agent_id"], row["total_tokens"]) for row in personal["by_agent"]] == [
        (str(job.child_agent_id), 25)
    ]
    org = (await client.get(f"/api/orgs/{OWNER.org_id}/usage")).json()
    assert Decimal(str(org["total_cost_usd"])) == Decimal("0.34")
    assert org["total_tokens_in"] + org["total_tokens_out"] == 34 and org["request_count"] == 2
    overview = (await client.get(f"{BASE}/overview?scope=org")).json()
    assert overview["active"] == overview["started"] == 0 and overview["eligible"] == 1
    assert Decimal(overview["billing"]["amount"]) == Decimal("0.34")
    child = f"{BASE}/agents/{job.child_agent_id}"
    row = (await client.get(child + "/performance?scope=self")).json()
    assert row["started"] == row["settled"]["tokens"] == 0
    assert (await client.get(child + "/runs?scope=self")).json()["items"] == []
    assert (
        await client.get(f"{BASE}/agents/{job.parent_agent_id}/performance?scope=self")
    ).status_code == 404
    return overview["as_of"]


async def restore(
    db: AsyncSession,
    http: AsyncClient,
    job: IndependentChatJob,
    role: OrganizationRoleGrant,
    view: dict,
    main: dict,
    summary_id: UUID,
    notice_id: UUID,
) -> None:
    cid = job.parent_conversation_id
    path = WORK + "/" + view["work_id"]
    snapshot = f"/api/conversations/{cid}/ag-ui/snapshot"
    search = {"conversation_id": str(cid), "main": main, "kind": "history", "query": "열람판"}
    org = await db.get_one(Organization, OWNER.org_id)
    user = await db.get_one(User, OWNER.user_id)
    form = {"email": user.email, "password": uuid4().hex}
    user.hashed_password = hash_password(form["password"])
    user.email_verified_at = datetime.now(UTC)
    user.last_active_org_id = OWNER.org_id
    second = uuid4()
    db.add(Organization(id=second, tenant_id=OWNER.tenant_id, name="B", slug="moldy-eg-1a-return"))
    await db.flush()
    db.add(OrganizationMember(tenant_id=OWNER.tenant_id, org_id=second, user_id=OWNER.user_id))
    await db.commit()

    async def login() -> dict[str, str]:
        res = await http.post("/api/auth/login", json=form)
        assert res.status_code == 200
        return {"X-CSRF-Token": res.json()["csrf_token"]}

    async def switch(oid: UUID) -> None:
        res = await http.post("/api/me/active-org", json={"org_id": str(oid)}, headers=headers)
        assert res.status_code == 200

    async def history(data: dict = search) -> Response:
        return await http.post("/api/moldy/history", json=data, headers=headers)

    def hidden(res: Response, code: int) -> None:
        assert res.status_code == code
        for value in (
            "delegation-summary",
            job.child_conversation_id,
            EMAIL,
            TEXT,
            job.id,
            summary_id,
            notice_id,
            job.child_agent_id,
            job.child_run_id,
        ):
            assert str(value) not in res.text

    headers = await login()
    assert (await http.get(HOME)).json()["unread_work_count"] == 1
    work = (await http.get(path)).json()
    assert work["result_refs"] == view["result_refs"] and work["summary_state"] == "completed"
    [notice] = (await http.get("/api/notifications")).json()["items"]
    assert notice["target"]["accessible"] and notice["target"]["id"]
    at = await ledger(http, job)
    assert (await http.post("/api/auth/logout", headers=headers)).is_success
    for url in (HOME, path, BASE + "/overview?scope=org"):
        hidden(await http.get(url), 401)
    headers = await login()
    assert (await http.get(path)).json() == work
    result = await history()
    assert result.status_code == 200 and TEXT in result.text and EMAIL in result.text
    ref = {**search, "kind": "history_range", "query": result.json()["items"][0]["ref"]}
    assert EMAIL in (await history(ref)).text
    assert EMAIL in (await http.get(snapshot)).text

    await switch(second)
    assert (await http.get(WORK)).json()["items"] == []
    hidden(await http.get(path), 404)
    hidden(await history(ref), 404)
    hidden(await http.get(BASE + "/overview?scope=org"), 404)
    await switch(OWNER.org_id)
    mark = {
        "action": "mark_read",
        "action_id": str(uuid4()),
        "main": main,
        "step_id": work["steps"][0]["step_id"],
        "expected_revision": work["revision"],
    }
    for _ in range(2):
        assert await deliver_result(db, job, OWNER) is None
        assert not await claim_next_input(db, context=OWNER, conversation_id=cid)
        await db.commit()
        assert (await http.post(path + "/actions", json=mark, headers=headers)).json()["read_at"]
    assert (await http.get(HOME)).json()["unread_work_count"] == 0

    await db.delete(role)
    await db.commit()
    for tab in ("overview", "agents", "organizations", "costs"):
        denied = await http.get(f"{BASE}/{tab}", params={"scope": "org", "as_of": at})
        hidden(denied, 404)
        assert "billing" not in denied.text
    await grant(db, role="admin")
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, False)
    await db.commit()
    hidden(await history(), 404)
    org.settings = with_feature(org.settings, CHAT_PAST_CONVERSATIONS, None)
    await db.commit()
    assert EMAIL in (await history()).text

    async def expect_redaction() -> None:
        for res in (await history(), await http.get(snapshot)):
            assert res.status_code == 200 and TEXT in res.text
            assert EMAIL not in res.text and "이메일" in res.text

    await config(db, "mask")
    await expect_redaction()
    assert not await db.scalar(select(MoldySummary.id).where(MoldySummary.status == "ready"))
    await config(db, "block")
    for res in (await history(), await http.get(snapshot)):
        assert res.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
        hidden(res, 422)
    await config(db, "off")
    assert EMAIL in (await history()).text
    await _require_email_guard(db, "redact")
    await expect_redaction()
    assert (await http.get(path)).status_code == 200
    [current] = (await http.get("/api/notifications")).json()["items"]
    assert current["target"]["accessible"] and current["id"] == notice["id"]
    await db.execute(
        delete(AgentSubAgentLink).where(AgentSubAgentLink.sub_agent_id == job.child_agent_id)
    )
    await db.commit()
    assert (await http.get(WORK)).json()["items"] == []
    hidden(await http.get(path), 404)
    notices = await http.get("/api/notifications")
    hidden(notices, 200)
    [item] = notices.json()["items"]
    assert notice["id"] == item["id"] and not item["link"]
    assert not any(item["target"][key] for key in ("id", "name", "accessible"))
    for suffix in ("destination", "result"):
        hidden(await http.get(f"/api/notifications/{item['id']}/{suffix}"), 404)
    hidden(await http.get(snapshot + f"?runId={summary_id}"), 404)
    hidden(await http.get(snapshot), 200)
    hidden(await history(), 200)
    hidden(await history(ref), 404)
    await ledger(http, job)
