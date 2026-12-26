from copy import deepcopy
from uuid import UUID

import pytest
from sqlalchemy import event as db_event
from sqlalchemy.orm import Session

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.langgraph_lifecycle_events import lifecycle_protocol_event
from app.agent_runtime.protocol_events import stored_protocol_event
from app.chat_recovery.fence import claim_run_owner, run_fence_scope
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication import RecipientPublication
from app.conversation_gate.snapshot import protect_snapshot
from app.models.conversation_run import ConversationRun
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services.ag_ui_snapshot_projection import AgUiRunSnapshot
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_platform import root_tools
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured

NAME = "moldy_visualize"
POINTS = [
    {"label": "첫째 주", "value": 0},
    {"label": "둘째 주", "value": -12.75},
    {"label": "셋째 주", "value": 376},
]


async def test_completed_main_charts_survive_the_web_gate(db, main_run, configured):
    assert NAME not in root_tools(main=False).names
    assert NAME not in root_tools(current=False).names
    tool = next(t for t in root_tools().tools if t.name == NAME)
    parent = await db.get_one(ConversationRun, UUID(main_run["typed_args"]["instruction_ref"]))
    run_id = UUID("5d4e9f7d-a283-498f-a7e1-04d448426d3e")

    @db_event.listens_for(db.sync_session, "before_flush")
    def assign_run(session: Session, *_: object) -> None:
        for row in session.new:
            if isinstance(row, ConversationRun) and row.conversation_id == parent.conversation_id:
                row.id = run_id

    req = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=parent.conversation_id,
            root_agent_id=parent.agent_id,
            context=unit_context(TEST_USER_ID),
            source="chat",
            input_preview="chart",
        ),
    )
    db_event.remove(db.sync_session, "before_flush", assign_run)
    assert req.run_id == run_id
    run = await db.get_one(ConversationRun, req.run_id)
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-chart")
    fence = claim_run_owner(run, "moldy-eg-e-chart")
    await db.commit()
    args = {"title": "매출 증감", "category": "기간", "unit": "원", "points": POINTS}
    from app.agent_runtime.moldy_platform import main_tools_scope
    from app.services.moldy_platform import read

    with run_fence_scope(fence), main_tools_scope(fence, read):
        for kind in ["line", "bar", "table"]:
            raw = await tool.ainvoke({"kind": kind, **args})
            assert "unavailable" not in raw
        tid = str(run.conversation_id)
        rid = str(run.id)
        policy = GatePolicy(
            tenant_id=run.tenant_id, mode="enforce", prohibit_original=True, surface="web_chat"
        )
        gate = NativeOutputGate(policy, run_id=rid, thread_id=tid)
        reply = stored_protocol_event(
            run_id=rid,
            thread_id=tid,
            seq=3,
            method="messages",
            data={"type": "ai", "id": "reply-one", "content": "여기 있습니다."},
        )
        checked = await gate.project(reply)
        finish = lifecycle_protocol_event(run_id=rid, thread_id=tid, seq=4, event="completed")
        other = NativeOutputGate(policy, run_id="different", thread_id=tid)
        wrong = lifecycle_protocol_event(
            run_id="different", thread_id=tid, seq=4, event="completed"
        )
        assert not any(e["method"] == "custom" for e in await other.project(wrong))
        child = stored_protocol_event(
            run_id=rid,
            thread_id=tid,
            seq=4,
            method="lifecycle",
            data={
                "event": "completed",
                "namespace": ["tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351"],
            },
        )
        assert not any(e["method"] == "custom" for e in await gate.project(child))
        events = await gate.project(finish)
        widgets = [e["data"]["payload"] for e in events if e["method"] == "custom"]
        assert [w["type"] for w in widgets] == ["chart", "chart", "data_table"]
        assert all(w["message_id"] == "reply-one" for w in widgets)
        for w in widgets:
            assert w["props"].get("series", w["props"].get("rows")) == POINTS
        assert not any(e["method"] == "custom" for e in await gate.project(finish))

        projector = AgUiV1Projector(thread_id=tid, run_id=rid, source_run_id=rid)
        publisher = RecipientPublication(policy, physical_id=rid, public_id=rid)
        snapshot = AgUiRunSnapshot(public_activity_types=["moldy.ui_data"], physical_run_id=rid)
        cards = []
        for event in [*checked, *events]:
            for frame in projector.project(event):
                body = frame.model_dump(mode="json", by_alias=True, exclude_none=True)
                visible = await publisher.publish(body, checked_row=True, discard_pending=False)
                if body.get("activityType") == "moldy.ui_data":
                    assert visible, body
                    cards.append(body)
                for row in visible:
                    snapshot.apply(row)
        assert len(cards) == 3
        assert sum(row["role"] == "activity" for row in snapshot.messages()) == 3

        async def hidden(body, *, checked_row=True):
            assert not await publisher.publish(body, checked_row=checked_row, discard_pending=False)

        await hidden(cards[0], checked_row=False)
        await hidden({**cards[0], "messageId": cards[1]["messageId"]})
        await hidden({**cards[0], "subagentRunId": "child"})
        for key, value in (
            ("run_id", "another"),
            ("message_id", "invalid"),
            ("public_message_id", "invalid"),
            ("type", "terminal"),
            ("extra", "private"),
        ):
            broken = deepcopy(cards[0])
            broken["content"][key] = value
            await hidden(broken)
        changed = deepcopy(cards[0])
        changed["content"]["props"]["series"][0]["label"] = "person@example.invalid"
        await hidden(changed)

        history = AgUiSnapshot.model_validate(
            {
                "threadId": tid,
                "messages": snapshot.messages(),
                "runId": rid,
                "selectedPhysicalRunId": rid,
                "messageLinks": [
                    {"messageId": mid, "runId": rid, "physicalRunId": rid, **link}
                    for mid, link in snapshot.links_by_id().items()
                ],
            }
        )
        assert run.conversation_id == parent.conversation_id and run.id == req.run_id
        verified = {str(parent.conversation_id), str(req.run_id)}
        unverified = history.model_copy(
            update={"thread_id": "deadcafe-abcd-4bad-8fac-a01012345678"}
        )
        with pytest.raises(GateRejected) as rejected:
            await protect_snapshot(unverified, policy, verified_server_ids=verified)
        assert rejected.value.reason == GateReason.POLICY_BLOCKED
        unbound = history.model_copy(deep=True)
        for link in unbound.message_links:
            link.physical_run_id = None
        shown = await protect_snapshot(unbound, policy, verified_server_ids=verified)
        assert sum(row.role == "activity" for row in shown.messages) == 3
        for typed in ("deadcafe-abcd-5bad-8fac-a01012345678", "run-01012345678"):
            for link in unbound.message_links:
                link.run_id = typed
            with pytest.raises(GateRejected) as missing:
                await protect_snapshot(unbound, policy, verified_server_ids=verified)
            assert missing.value.reason == GateReason.POLICY_BLOCKED
        restored = await protect_snapshot(history, policy, verified_server_ids=verified)
        assert sum(row.role == "activity" for row in restored.messages) == 3
        for link in history.message_links:
            if link.parent_message_id:
                link.run_id = "other-run"
        unrelated = await protect_snapshot(history, policy, verified_server_ids=verified)
        assert not any(row.role == "activity" for row in unrelated.messages)
