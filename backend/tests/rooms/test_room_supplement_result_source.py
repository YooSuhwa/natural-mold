"""Match every additional root answer to the model call that consumed its Room instructions."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution, room_context_for_run
from app.authz.room_work_audience import RoomAssignmentSummaryAudience, require_room_work_audience
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.config import settings
from app.conversation_gate import room_model_supplements as delivery
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy
from app.database import tenant_session
from app.feature_settings import CHAT_STEER, with_feature
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.room_journal import RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.conversation_run_state import transition_run
from app.services.room_followup_runtime import register_followup_runtime
from app.services.room_result_grade import current_room_result_is_public
from app.services.room_result_projection import read_room_result_event
from app.services.room_result_recovery import recover_room_result
from app.services.room_run_result_source import RoomRunResultSource, load_room_run_result_source
from app.services.trace_storage import append_events
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_followup import _start
from tests.rooms.test_room_retry_versions import _send, scene

__all__ = ["scene"]


@dataclass(frozen=True)
class _Physical:
    scene: DirectWork
    client: AsyncClient
    room: RoomExecutionContext
    run: UUID
    policy: GatePolicy
    fence: RunFence


@pytest.fixture
async def physical(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> _Physical:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(delivery, "tenant_session", lambda _: TestSession())
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, CHAT_STEER, True)
        await db.commit()
    work = await _start(scene, client)
    async with TestSession() as db:
        room = await room_context_for_run(db, work.run_id, actor=scene.actor, authz=scene.authz)
        policy = await read_room_text_policy(db, room.tenant_id)
        run = await db.get_one(ConversationRun, work.run_id)
        fence = claim_run_owner(run, "supplement-result-worker")
        await db.commit()
        with run_fence_scope(fence):
            await register_followup_runtime(db, room, work.run_id)
            await db.commit()
    return _Physical(scene, client, room, work.run_id, policy, fence)


async def _dispatch(
    physical: _Physical, *, previously_answered: set[str], reply_id: str | None, batch: int = 1
) -> UUID:
    room = physical.room
    for index in range(batch):
        accepted = await _send(
            physical.client,
            physical.scene,
            "room_followup",
            uuid4(),
            assignmentId=str(room.assignment_id),
            text=f"Revise the draft, item {index + 1}.",
        )
        assert accepted.get("assignmentId") == str(room.assignment_id), accepted
    call_id = uuid4()
    with run_fence_scope(physical.fence):
        async with delivery.room_supplements(
            room, physical.policy, answered=frozenset(previously_answered), call_id=call_id
        ):
            async with TestSession() as db:
                await recheck_room_execution(db, room, authz=physical.scene.authz)
                await acquire_execution_proof(db, room)
                assert await delivery.reserve_locked_supplements(db, room)
                await db.commit()
            if reply_id is not None:
                await delivery.confirm_supplement_reply(room, call_id=call_id, reply_id=reply_id)
    return call_id


async def _finish(
    physical: _Physical,
    reply_ids: list[str],
    *,
    streamed: bool = False,
    restart_last: bool = False,
    blank: frozenset[str] = frozenset(),
) -> tuple[RoomRunResultSource | None, int]:
    run_id, thread_id = str(physical.run), str(physical.room.conversation_id)
    stamped: list[dict[str, Any]] = []

    def publisher() -> ProtocolEventDelivery:
        return ProtocolEventDelivery(
            run_id=run_id, thread_id=thread_id, output_policy=physical.policy, trace_sink=stamped
        )

    writer = publisher()
    seq = 0

    async def emit(method: str, data: dict[str, Any]) -> None:
        nonlocal seq
        await writer.emit(
            stored_protocol_event(
                run_id=run_id, thread_id=thread_id, seq=seq, method=method, data=data
            )
        )
        seq += 1

    await emit("lifecycle", {"event": "running"})
    await emit("values", {"messages": [{"type": "human", "content": "Private provider history"}]})
    for index, reply_id in enumerate(reply_ids):
        if restart_last and index == len(reply_ids) - 1:
            writer = publisher()
        body = "" if reply_id in blank else f"Checked answer {index + 1}."
        if streamed and index == len(reply_ids) - 1:
            await emit("messages", {"event": "message-start", "role": "ai", "id": reply_id})
            for part in ("Checked ", f"answer {index + 1}."):
                await emit(
                    "messages",
                    {
                        "event": "content-block-delta",
                        "id": reply_id,
                        "index": 0,
                        "delta": {"type": "text-delta", "text": part},
                    },
                )
            await emit("messages", {"event": "message-finish", "id": reply_id})
        else:
            await emit("messages", {"id": reply_id, "type": "ai", "content": body})
    last = len(stamped)
    await emit("lifecycle", {"event": "completed"})
    async with TestSession() as db:
        record = await append_events(
            db,
            conversation_id=physical.room.conversation_id,
            assistant_msg_id=run_id,
            events_chunk=stamped,
            status="completed",
        )
        assert record is not None
        run = await db.get_one(ConversationRun, physical.run)
        await transition_run(db, run, "completed")
        await db.commit()
        return await load_room_run_result_source(
            db, run_id=physical.run, assignment_id=physical.room.assignment_id
        ), last


@pytest.mark.parametrize("streamed", [True, False])
async def test_confirmed_supplement_batch_selects_only_its_last_checked_answer(
    physical: _Physical, streamed: bool
) -> None:
    reply = "provider-final-answer"
    call_id = await _dispatch(
        physical, previously_answered={"original-answer"}, reply_id=reply, batch=2
    )

    async with TestSession() as db:
        rows = (await db.scalars(select(RoomSupplement).order_by(RoomSupplement.sequence_no))).all()
        assert len(rows) == 2
        assert all(
            r.dispatched_run_id == physical.run
            and r.dispatched_model_call_id == call_id
            and r.confirmed_reply_digest
            for r in rows
        )
        assert rows[0].confirmed_reply_digest == rows[1].confirmed_reply_digest
    result, last = await _finish(physical, ["original-answer", reply], streamed=streamed)
    assert result is not None and (result.body, result.ordinal, result.frame) == (
        "Checked answer 2.",
        last,
        0,
    )


@pytest.mark.parametrize(
    ("confirmations", "journal_replies", "accepted", "restart_last"),
    [
        pytest.param((), ("initial", "extra"), False, False, id="no-dispatch"),
        pytest.param((None,), ("initial", "first"), False, False, id="unconfirmed"),
        pytest.param(("first",), ("initial", "another"), False, False, id="other-reply"),
        pytest.param(("first",), ("initial", "first", "first"), False, True, id="reused-id"),
        pytest.param(
            ("first", "second"), ("initial", "second", "first"), False, False, id="reversed"
        ),
        pytest.param(("first", "second"), ("initial", "first"), False, False, id="missing-last"),
        pytest.param(("first", "second"), ("second",), False, False, id="missing-first"),
        pytest.param(("first",), ("first",), True, False, id="first-call-consumed"),
        pytest.param(
            ("first", "second"), ("initial", "first", "second"), True, False, id="two-calls"
        ),
    ],
)
async def test_extra_checked_answer_needs_matching_ordered_dispatch(
    physical: _Physical,
    confirmations: tuple[str | None, ...],
    journal_replies: tuple[str, ...],
    accepted: bool,
    restart_last: bool,
) -> None:
    answered = {"initial"} if journal_replies[0] == "initial" else set()
    for reply_id in confirmations:
        await _dispatch(physical, previously_answered=answered, reply_id=reply_id)
        if reply_id:
            answered.add(reply_id)
    result, last = await _finish(physical, list(journal_replies), restart_last=restart_last)
    if accepted:
        assert result is not None and (result.ordinal, result.body) == (
            last,
            f"Checked answer {len(journal_replies)}.",
        )
    else:
        assert result is None


@pytest.mark.parametrize(
    ("dispatched", "replies", "blank", "accepted"),
    [
        pytest.param(True, ("initial", "unused", "revised"), {"unused"}, True, id="followup"),
        pytest.param(True, ("initial", "unused", "revised"), set(), False, id="unused-has-text"),
        pytest.param(True, ("initial", "revised", "unused"), {"unused"}, False, id="blank-last"),
        pytest.param(False, ("unused", "revised"), {"unused"}, True, id="first-answer"),
        pytest.param(False, ("unused", "revised", "extra"), {"unused"}, False, id="extra"),
        pytest.param(False, ("initial", "unused", "extra"), {"unused"}, False, id="no-dispatch"),
    ],
)
async def test_a_blank_answer_that_was_asked_again_does_not_hide_the_result(
    physical: _Physical,
    dispatched: bool,
    replies: tuple[str, ...],
    blank: set[str],
    accepted: bool,
) -> None:
    if dispatched:
        await _dispatch(physical, previously_answered={"initial"}, reply_id="revised")
    result, last = await _finish(physical, list(replies), blank=frozenset(blank))
    if accepted:
        assert result is not None
        assert (result.ordinal, result.body) == (last, f"Checked answer {len(replies)}.")
    else:
        assert result is None


async def test_supplemented_fixed_run_recovers_only_to_the_original_requester(
    physical: _Physical, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    scene, room = physical.scene, physical.room
    reader = unit_context(OTHER_USER_ID)
    room_ref = f"room:{room.room_id}"
    authz = direct_work_authz(
        scene.room, scene.agents, extra=[(f"user:{reader.user_id}", "can_view", room_ref)]
    )
    async with tenant_session(scene.actor, maker=TestSession) as db:
        grant = ResourceGrant(
            tenant_id=reader.tenant_id,
            org_id=reader.org_id,
            resource_type="room",
            resource_id=room.room_id,
            relation="member",
            principal_type="user",
            principal_id=reader.user_id,
        )
        db.add(grant)
        await seed_confirmed_membership(db, reader.user_id, scene.room)
        assignment = await db.get_one(RoomAssignment, room.assignment_id)
        run = (
            await db.scalars(
                select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == physical.run)
            )
        ).one()
        assert assignment.identity_mode == "fixed"
        assert await current_room_result_is_public(db, assignment=assignment, physical=run)
        await db.commit()
    await _dispatch(physical, previously_answered={"original-answer"}, reply_id="revised-answer")
    source, _ = await _finish(physical, ["original-answer", "revised-answer"])
    assert source is not None
    await bind_request_authz(authz)
    assert await recover_room_result(reader, physical.run) is None
    result_id = await recover_room_result(scene.actor, physical.run)
    assert result_id is not None
    assert await recover_room_result(scene.actor, physical.run) == result_id
    async with tenant_session(scene.actor, maker=TestSession) as db:
        result = await db.get_one(RoomAssignmentResult, result_id)
        assert result.was_room_safe is False
        assert (result.trace_id, result.ordinal, result.frame, result.body) == (
            source.trace_id,
            source.ordinal,
            source.frame,
            "Checked answer 2.",
        )
        [event] = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.assignment_id == room.assignment_id,
                    RoomEvent.kind == "result.published",
                )
            )
        ).all()
        assert (event.origin_id, event.audience, event.recipient_user_id) == (
            physical.run,
            "requester",
            scene.actor.user_id,
        )
        own = await read_room_result_event(db, scene.actor, event, authz=authz)
        assert own and (own.status, own.body) == ("preview", result.body)
    async with tenant_session(reader, maker=TestSession) as db:
        await require_room_work_audience(
            db,
            reader,
            room.room_id,
            RoomAssignmentSummaryAudience(room.request_id, room.assignment_id),
            authz=authz,
        )
        assert await read_room_result_event(db, reader, event, authz=authz) is None
