"""Count one main summary charge across delivery, claim and read replays."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.async_tasks.results import deliver_result
from app.chat_recovery.fence import claim_run_owner
from app.hooks.base import ModelCharge
from app.models.execution_contract import Attempt
from app.models.memory import AgentMemorySettings
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.spend_events import pending
from app.services.spend_flush import write_daily_spend
from tests import test_moldy_self_task
from tests.conftest import TestSession, make_agent
from tests.test_conversation_inbox import OWNER
from tests.test_conversation_run_metrics_service import _snapshot
from tests.test_dashboard_analytics import BASE, grant
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_delegations import ROUTE, followup, review
from tests.test_moldy_returns import ended as ended
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import HOME
from tests.test_moldy_sessions import configured as configured

initial = test_moldy_self_task.main_run


@pytest.fixture
async def main_run(request, db, client, initial, configured):
    if not request.param:
        return initial
    agent = await make_agent(db, name="조사", model_id=configured, runtime_policy={"version": 1})
    db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
    await db.commit()
    proposal = review(initial, agent.id)
    card = (await client.post(ROUTE, json=proposal)).json()
    link = {
        **proposal,
        "request_id": str(uuid4()),
        "operation": "link",
        "confirmation_id": card["confirmation_id"],
    }
    assert (await client.post(ROUTE, json=link)).json()["action"] == "next_turn"
    body = await followup(db, initial)
    confirmed = (await client.post(ROUTE, json=review(body, agent.id))).json()
    assert confirmed["action"] == "delegate"
    body["typed_args"]["delegation"] = {
        "target_id": str(agent.id),
        "confirmation_id": confirmed["confirmation_id"],
    }
    return body


@pytest.mark.parametrize("main_run", [False, True], indirect=True, ids=["self", "delegated"])
async def test_one_summary_charge_survives_delivery_and_read_replays(
    db, client, main_run, ended, configured
):
    await grant(db, role="admin")
    before = await effects(db)
    receipt = await deliver_result(db, ended, OWNER)
    assert receipt and receipt.input and receipt.input.sender_run_id == ended.child_run_id
    await db.commit()
    cid = ended.parent_conversation_id
    claimed = await claim_next_input(db, context=OWNER, conversation_id=cid)
    assert claimed and claimed.run.execution_contract_version == 1
    run = claimed.run
    assert run.metadata_json is not None
    assert run.metadata_json["inbox_source"] == "subagent_result"
    assert run.metadata_json["moldy_result_notice"] == str(receipt.input.id)
    await transition_run(db, run, "running", worker_instance_id="summary")
    claim_run_owner(run, "summary")
    await transition_run(db, run, "completed")
    await db.commit()
    charge = ModelCharge(
        event_id=uuid4(), tokens_in=8, tokens_out=1, cost_usd=0.09, model_id=configured
    )
    metrics = replace(
        _snapshot(),
        terminal_state="completed",
        prompt_tokens=8,
        completion_tokens=1,
        estimated_cost=0.09,
        model_charges=(charge,),
    )
    for _ in range(2):
        await persist_run_metrics_and_usage(db, run=run, snapshot=metrics, model_name="scripted")
        await db.commit()
    entries = await pending(OWNER.tenant_id, TestSession, 10)
    assert [entry.event_id for entry in entries] == [charge.event_id]
    for _ in range(2):
        await write_daily_spend(db, entries)
        await db.commit()
    work = (await client.get(WORK)).json()["items"][0]
    assert work["summary_state"] == "completed" and not work["read_at"]
    assert work["result_refs"] == [str(ended.child_run_id)]
    action = {
        "action": "mark_read",
        "action_id": str(uuid4()),
        "step_id": work["steps"][0]["step_id"],
        "main": main_run["main"],
        "expected_revision": work["revision"],
    }
    for _ in range(2):
        assert await deliver_result(db, ended, OWNER) is None
        assert not await claim_next_input(db, context=OWNER, conversation_id=cid)
        await db.commit()
        assert (await client.post(f"{WORK}/{work['work_id']}/actions", json=action)).json()[
            "read_at"
        ]
        assert (await client.get(HOME)).json()["unread_work_count"] == 0
    expected = before.copy()
    for key in ("conversation_runs", "conversation_run_inputs", "spend_events", "token_usages"):
        expected[key] += 1
    assert await effects(db) == expected
    linked = (
        select(SpendEvent.event_id)
        .join(TokenUsage, SpendEvent.usage_id == TokenUsage.id)
        .join(Attempt, Attempt.spend_event_id == SpendEvent.event_id)
        .where(
            Attempt.run_id == run.id,
            TokenUsage.run_id == run.id,
            SpendEvent.settled_at.is_not(None),
            Attempt.outcome == "completed",
        )
    )
    assert (await db.scalars(linked)).one() == charge.event_id
    personal = (await client.get("/api/usage/summary?period=7d")).json()
    assert personal["total_tokens"] == 9 and personal["by_agent"] == []
    overview = (await client.get(f"{BASE}/overview?scope=org")).json()
    assert overview["started"] == overview["active"] == 0
    assert Decimal(overview["billing"]["amount"]) == Decimal("0.09")


@pytest.mark.parametrize("main_run", [True], indirect=True)
@pytest.mark.parametrize("changed", ["link", "policy"])
async def test_pending_result_cannot_start_after_change(db, client, ended, main_run, changed):
    from sqlalchemy import delete

    from app.models.agent_subagent import AgentSubAgentLink
    from app.schemas.conversation_gate import ConversationGateConfig
    from tests.test_conversation_gate_web_input_shapes import _publish_policy

    receipt = await deliver_result(db, ended, OWNER)
    assert receipt and receipt.input
    row = receipt.input
    await db.commit()
    before = await effects(db)
    path = WORK + "/" + (await client.get(WORK)).json()["items"][0]["work_id"]
    if changed == "link":
        await db.execute(
            delete(AgentSubAgentLink).where(
                AgentSubAgentLink.parent_agent_id == ended.parent_agent_id,
                AgentSubAgentLink.sub_agent_id == ended.child_agent_id,
            )
        )
        await db.commit()
        assert (await client.get(path)).status_code == 404
        page = await client.get(WORK)
        assert page.status_code == 200 and page.json() == {"items": [], "next_cursor": None}
    else:
        await _publish_policy(
            db, ConversationGateConfig(web_mode="enforce", prohibit_original=True)
        )
    assert not await claim_next_input(
        db, context=OWNER, conversation_id=ended.parent_conversation_id
    )
    await db.commit()
    await db.refresh(row)
    assert row.status == "canceled" and row.run_id is None
    assert await deliver_result(db, ended, OWNER) is None
    assert await effects(db) == before
