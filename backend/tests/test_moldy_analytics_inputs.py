from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import claim_run_owner
from app.config import settings
from app.hooks.base import ModelCharge
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.moldy import MoldyContext
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.models.web_change_receipt import WebChangeReceipt
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import conversation_run_queue_service as queue
from app.services import conversation_run_service as runs
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from tests.test_ag_ui_command_http import _body, _endpoint, _remote_predecessor
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_gate_web_input_shapes import draft as draft
from tests.test_conversation_inbox import OWNER
from tests.test_conversation_run_metrics_service import _snapshot
from tests.test_dashboard_analytics import BASE, grant
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured
from tests.test_web_changes import MARKER, edit

pytestmark = pytest.mark.usefixtures("detached_reader", "enabled")


async def effects(db: AsyncSession) -> dict[str, int]:
    return {
        model.__tablename__: int(await db.scalar(select(func.count()).select_from(model)) or 0)
        for model in (
            ConversationRun,
            ConversationRunInput,
            ConversationRunSteer,
            WebChangeReceipt,
            AgUiCommandReceipt,
            SpendEvent,
            TokenUsage,
        )
    }


async def overview(client: AsyncClient) -> int:
    result = await client.get(f"{BASE}/overview?scope=org")
    assert result.status_code == 200
    assert MARKER not in result.text
    return result.json()["started"]


async def test_home_block_replay_and_observation(
    client: AsyncClient, db: AsyncSession, configured: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)
    await grant(db, role="admin")
    await _publish_policy(
        db, ConversationGateConfig(web_mode="enforce", prohibit_original=True, on_detection="block")
    )
    start = await client.post(SESSIONS, json=request())
    assert start.status_code == 200
    address = start.json()
    cid = UUID(address["execution_conversation_id"])
    predecessor = await _remote_predecessor(db, cid)
    body = _body(cid)
    main = {
        k: address[k]
        for k in ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
    }
    body["forwardedProps"] = {"moldy": {"operation": "send", "main": main, "strategy": "enqueue"}}
    old = await overview(client)
    assert old == 0
    baseline = await effects(db)
    denied = await client.post(
        _endpoint(cid),
        json={
            **body,
            "runId": "blocked001",
            "messages": [{"id": "blocked", "role": "user", "content": MARKER}],
        },
    )
    assert denied.status_code == 422
    assert MARKER not in denied.text
    wake.assert_not_awaited()
    assert await effects(db) == baseline
    assert await overview(client) == old
    first = await client.post(_endpoint(cid), json=body)
    assert first.status_code == 200
    after = await effects(db)
    assert after["conversation_run_inputs"] == baseline["conversation_run_inputs"] + 1
    assert after["ag_ui_command_receipts"] == baseline["ag_ui_command_receipts"] + 1
    for table in ("spend_events", "token_usages", "conversation_runs"):
        assert after[table] == baseline[table]
    for _ in range(2):
        home = await client.get(HOME)
        assert home.status_code == 200
        assert home.json()["execution_conversation_id"] == str(cid)
        assert MARKER not in home.text
        replay = await client.post(_endpoint(cid), json=body)
        assert replay.status_code == 200
        assert first.headers["x-moldy-message-id"] == replay.headers["x-moldy-message-id"]
    await runs.transition_run(db, predecessor, "completed")
    await db.commit()
    claim = await queue.claim_next_input(db, context=OWNER, conversation_id=cid)
    assert claim
    await runs.transition_run(db, claim.run, "running", worker_instance_id="main-worker")
    fence = claim_run_owner(claim.run, "main-worker")
    assert fence.contract_version == 1
    await db.commit()
    assert claim.run.run_source == "CHAT" and claim.run.invoker_type == "user"
    charge = ModelCharge(
        event_id=uuid4(), tokens_in=8, tokens_out=4, cost_usd=0.12, model_id=configured
    )
    metrics = replace(_snapshot(), terminal_state="completed", model_charges=(charge,))
    for _ in range(2):
        await persist_run_metrics_and_usage(
            db, run=claim.run, snapshot=metrics, model_name="scripted-test"
        )
        await db.commit()
    await runs.transition_run(db, claim.run, "completed")
    await db.commit()
    billed = await effects(db)
    assert billed == {
        **after,
        "token_usages": after["token_usages"] + 1,
        "spend_events": after["spend_events"] + 1,
        "conversation_runs": after["conversation_runs"] + 1,
    }
    usage = (await db.scalars(select(TokenUsage))).one()
    assert usage.run_id == claim.run.id and usage.total_tokens == 12
    event = (await db.scalars(select(SpendEvent))).one()
    assert event.event_id == charge.event_id and event.usage_id == usage.id
    assert await overview(client) == old
    replay = await client.post(_endpoint(cid), json=body)
    assert replay.status_code == 200
    assert replay.headers["x-moldy-message-id"] == first.headers["x-moldy-message-id"]
    assert (await client.get(HOME)).status_code == 200
    current = await db.scalar(
        select(MoldyContext).where(MoldyContext.execution_conversation_id == cid)
    )
    assert current is not None
    current.context_revision += 1
    await db.commit()
    stale = await client.post(_endpoint(cid), json={**body, "runId": "changed9"})
    assert stale.status_code == 409
    assert await effects(db) == billed
    assert await overview(client) == old
    for item in await db.scalars(select(ConversationRunInput)):
        assert MARKER not in str(item.input_payload)


async def test_queue_edit_counts_only_the_new_run(
    client: AsyncClient, db: AsyncSession, draft: Conversation
) -> None:
    await grant(db, role="admin")
    cid = draft.id
    await _publish_policy(db, ConversationGateConfig(web_mode="enforce", prohibit_original=True))

    async def send(key: str) -> UUID:
        payload = {
            **_body(cid),
            "runId": key,
            "messages": [{"id": key, "role": "user", "content": key}],
            "forwardedProps": {"moldy": {"operation": "send", "strategy": "enqueue"}},
        }
        result = await client.post(_endpoint(cid), json=payload)
        assert result.status_code == 200
        entry = await db.scalar(
            select(ConversationRunInput)
            .where(
                ConversationRunInput.conversation_id == cid,
                ConversationRunInput.status == "pending",
            )
            .order_by(ConversationRunInput.position.desc())
            .limit(1)
        )
        assert entry
        return entry.id

    start = await send("start001")
    first = await queue.claim_next_input(db, context=OWNER, conversation_id=cid)
    assert first and first.input.id == start
    await runs.transition_run(db, first.run, "running", worker_instance_id="local-predecessor")
    await db.commit()
    rid = first.run.id
    other = await send("queued02")
    item = await send("queued03")
    assert item != other
    old = await overview(client)
    assert old == 1
    before = await effects(db)
    url = f"/api/conversations/{cid}/run-inputs/{item}"
    req = edit(uuid4(), item, MARKER)
    for _ in range(2):
        response = await client.patch(url, json=req)
        assert response.status_code == 200
        assert response.json()["revision"] == 2 and MARKER not in response.text
    stale = await client.patch(url, json=edit(uuid4(), item, "old-version"))
    assert stale.status_code == 409
    reorder = {
        "ordered_input_ids": [str(item), str(other)],
        "expected_revisions": {str(item): 2, str(other): 1},
    }
    order_url = f"/api/conversations/{cid}/run-inputs/reorder"
    moved = await client.post(order_url, json=reorder)
    assert moved.status_code == 200
    assert [entry["id"] for entry in moved.json()] == [str(item), str(other)]
    assert MARKER not in moved.text
    stale_order = await client.post(order_url, json=reorder)
    assert stale_order.status_code == 409
    after = await effects(db)
    assert after == {**before, "web_change_receipts": before["web_change_receipts"] + 1}
    assert await overview(client) == old
    run = await db.get_one(ConversationRun, rid)
    await runs.transition_run(db, run, "completed")
    await db.commit()
    claim = await queue.claim_next_input(db, context=OWNER, conversation_id=cid)
    assert claim and claim.input.id == item
    assert MARKER not in str(claim.input.input_payload)
    await runs.transition_run(db, claim.run, "running", worker_instance_id="local-observer")
    await db.commit()
    assert claim.run.run_source == "CHAT" and claim.run.invoker_type == "user"
    remaining = await db.get_one(ConversationRunInput, other)
    assert remaining.status == "pending" and "queued02" in str(remaining.input_payload)
    assert await overview(client) == old + 1
    assert (await effects(db))["conversation_runs"] == before["conversation_runs"] + 1
