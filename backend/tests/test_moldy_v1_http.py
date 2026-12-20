"""Drive the shared web examples through real HTTP handlers with isolated test identities."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
from app.dependencies import CurrentUser, get_current_user
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyStep, MoldyWork
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import conversation_run_queue_worker
from app.services.conversation_run_queue_service import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import _endpoint, _remote_predecessor
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_steer_routes import enabled as enabled
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversation_inbox import OWNER
from tests.test_moldy_admission import seed_main
from tests.test_moldy_analytics_inputs import effects
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_web_changes import MARKER

pytestmark = pytest.mark.usefixtures("enabled", "detached_reader")
SAMPLES = Path(__file__).resolve().parents[2] / "docs/contracts/moldy-eg-v1/cases.json"
EXAMPLES: dict[str, dict[str, Any]] = {r["id"]: r for r in json.loads(SAMPLES.read_text())}
KINDS = {"send", "steer", "queue_edit", "promote", "apply", "retry"}


def test_all_examples_have_an_http_driver() -> None:
    examples = json.loads(SAMPLES.read_text())
    assert len(EXAMPLES) == len(examples) >= 38
    assert {case["kind"] for case in examples} == KINDS | {"work_update"}


def bind_values(obj: Any, cid: UUID, rid: UUID, iid: UUID | None, policy: str) -> Any:
    value = json.dumps(obj, ensure_ascii=False)
    for suffix, mapped in [(1, cid), (4, cid), (3, rid), (7, iid)]:
        if mapped:
            value = value.replace(f"81000000-0000-4000-8000-{suffix:012}", str(mapped))
    if policy in ("block", "mask"):
        value = value.replace("서울 지점", MARKER).replace(
            "부산 지점", "other-sample@example.invalid"
        )
    return json.loads(value)


@pytest.mark.parametrize("case", [k for k, row in EXAMPLES.items() if row["kind"] in KINDS])
async def test_http_contract(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    row = EXAMPLES[case]
    state = row["initial"]
    kind = row["kind"]
    policy = state["policy"]
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    config = ConversationGateConfig(
        web_mode="enforce" if state.get("protected", True) else "off",
        prohibit_original=state.get("protected", True),
        on_detection="block" if policy == "block" else "redact",
    )
    if state["main"]:
        ctx, _ = await seed_main(db)
        cid = ctx.execution_conversation_id
        conv = await db.get_one(Conversation, cid)
        conv.active_branch_checkpoint_id = state["main"]["checkpoint_id"]
        run = (await db.scalars(select(ConversationRun))).one()
    else:
        cid = await seed_conversation_with_agent()
        run = await _remote_predecessor(db, cid)
    await _publish_policy(db, config)
    rid = run.id
    if state.get("protected", True):
        gate = await current_web_ingress_policy(db, OWNER.tenant_id)
        run.metadata_json = {
            **(run.metadata_json or {}),
            ADMISSION_METADATA_KEY: gate.to_snapshot(),
        }
    await db.commit()
    iid = None
    if kind in {"queue_edit", "promote", "apply", "retry"}:
        seed = EXAMPLES["main" if state["main"] else "legacy"]
        data = bind_values(seed["request"], cid, rid, None, "allow")
        data["messages"][0]["content"] = "previous"
        data["runId"] = "initial123"
        data["forwardedProps"]["moldy"]["strategy"] = "enqueue"
        res = await client.post(_endpoint(cid), json=data)
        assert res.status_code == 200, ("seed", res.status_code, res.text[:120])
        pending = (
            await db.scalars(
                select(ConversationRunInput).where(ConversationRunInput.status == "pending")
            )
        ).one()
        iid = pending.id
        pending.revision = 4 if state.get("prior") else state["queue_revision"]
        await db.commit()
    if kind == "retry" or case == "no-predecessor":

        class Saved:
            async def alist(self, config: dict[str, Any]) -> AsyncIterator[SimpleNamespace]:
                assert config["configurable"]["thread_id"] == str(cid)
                key = state["main"]["checkpoint_id"]
                yield SimpleNamespace(
                    config={"configurable": {**config["configurable"], "checkpoint_id": key}},
                    checkpoint={"id": key},
                    parent_config=None,
                    metadata={},
                )

        monkeypatch.setattr(
            "app.services.ag_ui_queue_branch.conversation_checkpointer",
            AsyncMock(return_value=Saved()),
        )
    if kind == "retry":
        await transition_run(db, run, "completed")
        await db.commit()
        claimed = await claim_next_input(db, context=OWNER, conversation_id=cid)
        assert claimed and claimed.input.id == iid
        await transition_run(db, claimed.run, "running", worker_instance_id="retry-example")
        await transition_run(db, claimed.run, "failed")
        await db.commit()
    if case in {"apply-blocked", "promote-blocked", "retry-blocked"}:
        original = ingress.inspect_with_observations

        async def refuse_existing(
            policy: GatePolicy, text: str, **kwargs: Any
        ) -> tuple[str, tuple[tuple[str, int], ...]]:
            if "previous" in text:
                raise GateRejected(GateReason.POLICY_BLOCKED)
            return await original(policy, text, **kwargs)

        monkeypatch.setattr(ingress, "inspect_with_observations", refuse_existing)
    if state.get("completed") or case == "no-predecessor":
        await transition_run(db, run, "completed")
        await db.commit()
    if state.get("enabled") is False:
        monkeypatch.setattr(settings, "chat_steer_enabled", False)
    if policy == "unavailable":
        monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    if prior := state.get("prior"):
        earlier = EXAMPLES[prior]
        before = await client.request(
            earlier["method"],
            bind_values(earlier["path"], cid, rid, iid, policy),
            json=bind_values(earlier["request"], cid, rid, iid, policy),
        )
        assert before.status_code == 200, ("prior", before.status_code, before.text[:115])
    body = bind_values(row["request"], cid, rid, iid, policy)
    address = bind_values(row["path"], cid, rid, iid, policy)
    if case == "changed-predecessor":
        body["expected_predecessor_run_id"] = state["predecessor"]
    launch_next = AsyncMock()
    enqueue = AsyncMock(wraps=conversation_run_queue_worker.enqueue_run)
    monkeypatch.setattr(conversation_run_queue_worker, "enqueue_run", enqueue)
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.launch_claimed_input", launch_next
    )
    before_counts = await effects(db)
    response = await client.request(row["method"], address, json=body)
    assert response.status_code == row["expected"]["http"], (
        case,
        response.status_code,
        response.text[:130],
    )
    if case.endswith("-blocked"):
        assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
    assert MARKER not in response.text
    after = await effects(db)
    for k in ("spend_events", "token_usages"):
        assert after[k] == before_counts[k]
    if case == "no-predecessor":
        assert iid and response.json()["status"] == "claimed"
        entry = await db.get_one(ConversationRunInput, iid, populate_existing=True)
        assert entry.run_id and entry.run_id != rid
        assert str(entry.run_id) == response.json()["run_id"]
        assert after["conversation_runs"] == before_counts["conversation_runs"] + 1
        assert after["web_change_receipts"] == before_counts["web_change_receipts"] + 1
        again = await client.request(row["method"], address, json=body)
        assert again.status_code == 200 and again.json()["run_id"] == str(entry.run_id)
        assert await effects(db) == after
        assert launch_next.await_count + enqueue.await_count == 1
        if launch_next.await_count:
            launch_next.assert_awaited_once_with(iid)
        else:
            assert enqueue.await_args and enqueue.await_args.kwargs == {
                "input_id": iid,
                "run_id": entry.run_id,
            }
    else:
        assert after["conversation_runs"] == before_counts["conversation_runs"]
        launch_next.assert_not_awaited()
        enqueue.assert_not_awaited()
    if response.status_code >= 400 or state.get("prior"):
        assert before_counts == after
    if response.status_code < 400:
        if kind in {"send", "retry"}:
            assert after["conversation_run_inputs"] == before_counts["conversation_run_inputs"] + 1
        if kind in {"steer", "apply"}:
            assert after["conversation_run_steers"] == before_counts["conversation_run_steers"] + 1
            command = (await db.scalars(select(ConversationRunSteer))).one()
            assert command.run_id == rid and command.status == "pending"
            if kind == "steer":
                frames = [
                    json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")
                ]
                expected = bind_values(row["expected"]["sse"], cid, rid, iid, policy)
                (frame,) = [f for f in frames if f.get("name") == expected["name"]]
                value = frame["value"]
                received = value["receipt"]
                assert value["receiptId"] == received["id"] == str(command.id)
                assert received["created_at"]
                expected["value"]["receiptId"] = expected["value"]["receipt"]["id"] = str(
                    command.id
                )
                expected["value"]["receipt"]["created_at"] = received["created_at"]
                assert value == expected["value"]
                repeat = await client.request(row["method"], address, json=body)
                assert repeat.status_code == 200
                assert str(command.id) in repeat.text
                assert await effects(db) == after
        if kind in {"queue_edit", "apply", "promote"} and not state.get("prior"):
            receipts = after["web_change_receipts"] - before_counts["web_change_receipts"]
            assert receipts == int("action_id" in body)
            assert iid
            queued = await db.get_one(ConversationRunInput, iid, populate_existing=True)
            if kind == "promote":
                assert queued.priority > 0
            elif kind == "apply":
                assert queued.status != "pending"
            else:
                assert queued.revision == state["queue_revision"] + 1
        if revision := row["expected"].get("revision"):
            assert response.json()["revision"] == revision
        if policy == "mask":
            visible = row["expected"]["display"].replace("[가림]", "[이메일]")
            assert visible in response.text, response.json().get("input_payload")
            assert iid
            stored = await db.get_one(ConversationRunInput, iid, populate_existing=True)
            assert visible in str(stored.input_payload) and MARKER not in str(stored.input_payload)
    current = await db.get_one(ConversationRun, rid, populate_existing=True)
    assert bool(current.cancel_requested_at) == bool(row["expected"]["delta"]["canceled"])


@pytest.mark.parametrize("case", [k for k, row in EXAMPLES.items() if row["kind"] == "work_update"])
async def test_card_contract(
    db: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    main_run: dict[str, Any],
    test_app: FastAPI,
) -> None:
    row = EXAMPLES[case]
    state = row["initial"]
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", True)
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    await _publish_policy(
        db,
        ConversationGateConfig(
            web_mode="enforce",
            prohibit_original=True,
            on_detection="block" if state["policy"] == "block" else "redact",
        ),
    )
    task = await client.post(WORK, json=main_run)
    assert task.status_code == 201, task.status_code
    work = (await db.scalars(select(MoldyWork))).one()
    step = (await db.scalars(select(MoldyStep))).one()
    job = (await db.scalars(select(IndependentChatJob))).one()
    assert job.child_run_id
    child = await db.get_one(ConversationRun, job.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="contract-task")
    wid, sid, rid = work.id, step.id, child.id
    work.revision = state["work_revision"]
    await db.commit()

    def bound(sample: dict[str, Any]) -> dict[str, Any]:
        request = dict(sample["request"])
        request["main"] = dict(main_run["main"])
        request["step_id"] = str(sid)
        if sample["id"] == "stale-context":
            request["main"]["context_revision"] += 1
        if state["policy"] == "block":
            request["change_text"] = MARKER
        return request

    url = f"{WORK}/{wid}/actions"
    if prior := state.get("prior"):
        existing = await client.post(url, json=bound(EXAMPLES[prior]))
        assert existing.status_code == 200, ("prior", existing.status_code)
    if not state["owner"]:
        colleague = CurrentUser(
            id=uuid4(), email="other@example.invalid", name="Colleague", is_super_user=False
        )
        await ensure_unit_scope(db, colleague)
        await db.commit()

        async def as_other_member() -> CurrentUser:
            return colleague

        monkeypatch.setitem(test_app.dependency_overrides, get_current_user, as_other_member)
    before = await effects(db)
    old = (await db.get_one(MoldyWork, wid, populate_existing=True)).revision
    response = await client.post(url, json=bound(row))
    assert response.status_code == row["expected"]["http"], (
        case,
        response.status_code,
        response.text[:100],
    )
    if case.endswith("-blocked"):
        assert response.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
    assert MARKER not in response.text
    if response.status_code == 200:
        result = response.json()
        assert result["revision"] == row["expected"]["revision"]
        assert result["work_id"] == str(wid)
        (actual_step,) = [item for item in result["steps"] if item["step_id"] == str(sid)]
        assert actual_step["state"] == row["expected"]["step_state"]
        accepted = (await db.scalars(select(ConversationRunSteer))).one()
        assert result["receipt_id"] == str(accepted.id)
        replay = await client.post(url, json=bound(row))
        assert replay.status_code == 200
        assert replay.json()["receipt_id"] == response.json()["receipt_id"]
    launch.assert_awaited_once()
    applied = row["expected"]["delta"]["stored"]
    after = await effects(db)
    assert after["conversation_run_steers"] == before["conversation_run_steers"] + applied
    assert after["web_change_receipts"] == before["web_change_receipts"] + applied
    for key in ("spend_events", "token_usages", "conversation_runs", "conversation_run_inputs"):
        assert after[key] == before[key]
    assert (await db.get_one(MoldyWork, wid, populate_existing=True)).revision == old + applied
    current = await db.get_one(ConversationRun, rid, populate_existing=True)
    assert current.status == "running" and current.cancel_requested_at is None
