from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.conversation_gate.policy import GatePolicy
from app.database import bind_tenant
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.model import Model
from app.services import room_run_result_source as source
from app.services.ag_ui_journal import JournalEntry
from app.services.trace_storage import append_events
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.room_execution_fixture import seed_unit_room_execution


def _event(
    run: UUID, thread: UUID, seq: int, data: dict[str, Any], *, method: str = "messages"
) -> StoredProtocolEvent:
    return stored_protocol_event(
        run_id=str(run), thread_id=str(thread), seq=seq, method=method, data=data
    )


@pytest.mark.parametrize("stream", [False, True])
async def test_only_completed_bound_room_journal_has_result_source(
    db: AsyncSession, stream: bool
) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    rid, cid = rows.run.id, rows.conversation.id
    policy = GatePolicy(tenant_id=rows.actor.tenant_id, mode="off", surface="room_text")
    rows.run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    rows.run.status, rows.run.is_active = "completed", False
    trace = [
        _event(rid, cid, 0, {"event": "running"}, method="lifecycle"),
        _event(
            rid,
            cid,
            1,
            {"messages": [{"type": "ai", "content": "private snapshot"}]},
            method="values",
        ),
    ]
    if stream:
        for data in [
            {"event": "message-start", "role": "ai", "id": "reply"},
            {
                "event": "content-block-delta",
                "index": 0,
                "id": "reply",
                "delta": {"type": "text-delta", "text": "room-token-"},
            },
            {
                "event": "content-block-delta",
                "index": 0,
                "id": "reply",
                "delta": {"type": "text-delta", "text": "result"},
            },
            {"event": "message-finish", "id": "reply"},
        ]:
            trace.append(_event(rid, cid, len(trace), data))
    else:
        trace.append(
            _event(
                rid, cid, len(trace), {"type": "ai", "id": "reply", "content": "room-token-result"}
            )
        )
    trace.append(_event(rid, cid, len(trace), {"event": "completed"}, method="lifecycle"))
    # Drive the protected native writer. Its finish can expand one source frame into
    # a checked text tail and a separately positioned finish in the durable journal.
    stamped: list[dict[str, Any]] = []
    writer = ProtocolEventDelivery(
        run_id=str(rid), thread_id=str(cid), output_policy=policy, trace_sink=stamped
    )
    for event in trace:
        await writer.emit(event)
    position = next(
        i
        for i, event in enumerate(stamped, 1)
        if event["method"] == "messages"
        and (event["data"].get("type") == "ai" or event["data"].get("event") == "message-finish")
    )
    record = await append_events(
        db, conversation_id=cid, assistant_msg_id=str(rid), events_chunk=stamped, status="completed"
    )
    assert record is not None
    assert await source.load_room_run_result_source(db, run_id=rid, assignment_id=uuid4()) is None
    result = await source.load_room_run_result_source(
        db, run_id=rid, assignment_id=rows.assignment.id
    )
    assert result == source.RoomRunResultSource(record.id, position, 0, "room-token-result")
    # A credential that becomes active after the trace write still needs masking.
    model = await db.get_one(Model, rows.agent.model_id)
    model.base_url = "https://test:room-token-result@example.invalid"
    await db.flush()
    masked = await source.load_room_run_result_source(
        db, run_id=rid, assignment_id=rows.assignment.id
    )
    assert masked is not None and masked.body == "<redacted>"
    rows.run.metadata_json = {}
    await db.flush()
    assert (
        await source.load_room_run_result_source(db, run_id=rid, assignment_id=rows.assignment.id)
        is None
    )


@pytest.mark.parametrize(
    "change",
    [
        "unstamped",
        "wrong_stamp",
        "child",
        "checkpoint",
        "tool",
        "mixed",
        "partial",
        "error",
        "unexpected",
    ],
)
def test_rejects_unproven_mixed_or_partial_source(change: str) -> None:
    stamp = "a" * 64
    rid, cid = uuid4(), uuid4()
    events = [
        _event(rid, cid, 0, {"event": "message-start", "role": "ai", "id": "reply"}),
        _event(
            rid,
            cid,
            1,
            {
                "event": "content-block-delta",
                "index": 0,
                "id": "reply",
                "delta": {"type": "text-delta", "text": "answer"},
            },
        ),
        _event(rid, cid, 2, {"event": "message-finish", "id": "reply"}),
        _event(rid, cid, 3, {"event": "completed"}, method="lifecycle"),
    ]
    if change == "child":
        events[1]["namespace"] = ["tools:child"]
    if change == "checkpoint":
        events[1]["checkpoint_ns"] = "child:secret"
    if change == "tool":
        events[1]["data"]["delta"] = {"type": "tool-call-delta", "args": "private"}
    if change == "mixed":
        events[1]["data"]["id"] = "other"
    if change == "partial":
        del events[2]
    if change == "error":
        events[-1]["data"] = {"event": "failed"}
    if change == "unexpected":
        events[1]["data"]["raw_reasoning"] = "private"
    answer = source._Answer()
    stored_pin = {"unstamped": None, "wrong_stamp": "other"}.get(change, stamp)
    accepted = all(
        answer.accept(
            JournalEntry(
                i,
                str(i),
                (event,),
                conversation_gate_version=stored_pin,
            ),
            stamp,
        )
        for i, event in enumerate(events, 1)
    )
    assert not accepted
