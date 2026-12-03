"""Recover a checked physical answer, then release its exact version through the Room command."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.policy import read_room_publication_policy
from app.database import tenant_session
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.job import Job
from app.models.organization import Tenant
from app.models.room import Room
from app.models.room_file import RoomFileCandidate
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomMessage
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import room_result_recovery
from app.services.ag_ui_control_commands import CONTROL_RUN_PREFIX
from app.services.conversation_run_state import transition_run
from app.services.room_commands import submit_room_command
from app.services.room_generated_result import FILE_RESULT_JOB
from app.services.room_result_grade import assignment_output_eligible, physical_output_eligible
from app.services.room_result_projection import read_room_result_event
from app.services.room_result_recovery import recover_room_result
from app.services.tenants.versioning import bump_timestamp
from app.services.trace_storage import append_events
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


@dataclass(frozen=True)
class _Finished:
    rows: ExecutionRows
    reader: OrgContext
    authz: AuthzService


async def _finish(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str,
    answer: str = "Checked Room answer.",
) -> _Finished:
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, identity_mode=mode)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    authz = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{reader.user_id}", verb, f"room:{rows.room.id}")
            for verb in ("can_view", "can_post", "can_manage_work")
        ],
    )
    await bind_request_authz(authz)
    await admit_room_execution_text(db, rows)
    policy = await read_room_publication_policy(db, rows.actor.tenant_id)
    rows.run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    physical = (
        await db.scalars(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == rows.run.id))
    ).one()
    rows.assignment.room_output_public_eligible = await assignment_output_eligible(
        db, rows.assignment, rows.request
    )
    physical.room_output_public_eligible = await physical_output_eligible(
        db, rows.assignment, rows.request, rows.run
    )
    assert physical.room_output_public_eligible == (mode == "fixed")
    run_id, thread_id = str(rows.run.id), str(rows.conversation.id)
    journal = []
    writer = ProtocolEventDelivery(
        run_id=run_id, thread_id=thread_id, output_policy=policy, trace_sink=journal
    )
    for seq, (method, data) in enumerate(
        [
            ("lifecycle", {"event": "running"}),
            (
                "values",
                {"messages": [{"type": "human", "content": "nonpublic native graph state"}]},
            ),
            ("messages", {"id": "answer-one", "type": "ai", "content": answer}),
            ("lifecycle", {"event": "completed"}),
        ]
    ):
        await writer.emit(
            stored_protocol_event(
                run_id=run_id, thread_id=thread_id, seq=seq, method=method, data=data
            )
        )
    await append_events(
        db,
        conversation_id=rows.conversation.id,
        assistant_msg_id=run_id,
        events_chunk=journal,
        status="completed",
    )
    await transition_run(db, rows.run, "completed")
    await db.commit()
    return _Finished(rows, reader, authz)


def _wire(
    room_id: UUID, assignment_id: UUID, result_id: UUID, request_id: UUID, version: int = 1
) -> RunAgentInput:
    cmd = {
        "operation": "room_publish",
        "clientRequestId": str(request_id),
        "assignmentId": str(assignment_id),
        "resultId": str(result_id),
        "expectedVersion": version,
    }
    return _envelope(room_id, cmd)


def _envelope(room_id: UUID, command: dict) -> RunAgentInput:
    return RunAgentInput.model_validate(
        {
            "threadId": str(room_id),
            "runId": f"{CONTROL_RUN_PREFIX}{command['operation']}:{command['clientRequestId']}",
            "state": {},
            "messages": [],
            "tools": [],
            "context": [],
            "protocolVersion": "1.0",
            "forwardedProps": {"moldy": command},
        }
    )


async def _publish(
    actor: OrgContext, authz: AuthzService, room_id: UUID, wire: RunAgentInput
) -> list[dict]:
    async with tenant_session(actor, maker=TestSession) as db:
        response = await submit_room_command(db, actor, authz, room_id, wire)
        frames = []
        async for chunk in response.body_iterator:
            frame = chunk if isinstance(chunk, str) else bytes(chunk).decode()
            frames.append(json.loads(frame.removeprefix("data: ").strip()))
        return frames


async def _events(db: AsyncSession, room_id: UUID) -> list[RoomEvent]:
    return list(
        await db.scalars(
            select(RoomEvent)
            .where(RoomEvent.room_id == room_id, RoomEvent.kind == "result.published")
            .order_by(RoomEvent.seq)
        )
    )


async def test_private_native_result_requires_requester_and_exact_version_to_release(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="per_user")
    rows, reader, authz = case.rows, case.reader, case.authz
    room_id, run_id, assignment = rows.room.id, rows.run.id, rows.assignment.id
    assert await recover_room_result(reader, run_id) is None
    result_id = await recover_room_result(rows.actor, run_id)
    assert result_id is not None
    assert await recover_room_result(rows.actor, run_id) == result_id
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        [preview] = await _events(verify, room_id)
        assert (
            preview.origin_id,
            preview.audience,
            preview.recipient_user_id,
            preview.assignment_id,
        ) == (run_id, "requester", rows.actor.user_id, assignment)
        own = await read_room_result_event(verify, rows.actor, preview, authz=authz)
        assert own and (own.body, own.can_publish, own.status) == (
            "Checked Room answer.",
            True,
            "preview",
        )
        with queue_resource_sql(verify) as denied_reads:
            assert await read_room_result_event(verify, reader, preview, authz=authz) is None
        assert not any("room_assignment_results.body" in query.lower() for query in denied_reads)
    cmd_id = uuid4()
    command = _wire(room_id, assignment, result_id, cmd_id)
    for actor, wire, status in [
        (reader, command, 404),
        (rows.actor, _wire(room_id, uuid4(), result_id, cmd_id), 404),
        (rows.actor, _wire(room_id, assignment, uuid4(), cmd_id), 404),
        (rows.actor, _wire(room_id, assignment, result_id, cmd_id, version=2), 409),
    ]:
        with pytest.raises(AppError) as denied:
            await _publish(actor, authz, room_id, wire)
        assert denied.value.status == status
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        assert not await verify.scalar(
            select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == cmd_id)
        )
        assert len(await _events(verify, room_id)) == 1
    first = await _publish(rows.actor, authz, room_id, command)
    assert [event["type"] for event in first] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert first[1]["value"]["resultId"] == str(result_id)
    assert first[1]["value"] == (await _publish(rows.actor, authz, room_id, command))[1]["value"]
    with pytest.raises(AppError) as changed_replay:
        await _publish(
            rows.actor, authz, room_id, _wire(room_id, assignment, result_id, cmd_id, version=2)
        )
    assert changed_replay.value.status == 409
    with pytest.raises(AppError) as repeated_release:
        await _publish(rows.actor, authz, room_id, _wire(room_id, assignment, result_id, uuid4()))
    assert repeated_release.value.status == 409
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        preview, published = await _events(verify, room_id)
        result = await verify.get_one(RoomAssignmentResult, result_id)
        assert str(result.approved_receipt_id) == first[1]["value"]["receiptId"]
        assert (published.audience, published.origin_id, published.object_version) == (
            "room",
            result.approved_receipt_id,
            result.version,
        )
        assert await read_room_result_event(verify, reader, preview, authz=authz) is None
        shared = await read_room_result_event(verify, reader, published, authz=authz)
        assert shared and (shared.body, shared.agent_id, shared.can_publish) == (
            "Checked Room answer.",
            rows.agent.id,
            False,
        )
        assert not await verify.scalar(select(Job.id).where(Job.type == FILE_RESULT_JOB))
        assert not await verify.scalar(select(RoomFileCandidate.id))
        assert await verify.scalar(select(func.count()).select_from(RoomAssignmentResult)) == 1

    rows.period.ended_at = datetime.now(UTC)
    await db.flush()
    await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    await db.commit()
    with pytest.raises(AppError) as rejoined:
        await _publish(rows.actor, authz, room_id, command)
    assert rejoined.value.status == 404
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        preview, release = await _events(verify, room_id)
        assert await read_room_result_event(verify, rows.actor, preview, authz=authz) is None
        assert await read_room_result_event(verify, rows.actor, release, authz=authz) is not None


async def test_fixed_result_is_room_visible_and_needs_no_preview_approval(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="fixed")
    rows = case.rows
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        [event] = await _events(verify, rows.room.id)
        view = await read_room_result_event(verify, case.reader, event, authz=case.authz)
        assert view and (view.id, view.audience, view.status, view.can_publish) == (
            result_id,
            "room",
            "published",
            False,
        )
    with pytest.raises(AppError) as duplicate:
        await _publish(
            rows.actor,
            case.authz,
            rows.room.id,
            _wire(rows.room.id, rows.assignment.id, result_id, uuid4()),
        )
    assert duplicate.value.status == 409


async def test_new_attempt_cannot_release_predecessor_preview(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="per_user")
    rows = case.rows
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    new = await next_room_attempt(db, rows)
    await db.commit()
    for attempt, status in ((new.assignment.id, 404), (rows.assignment.id, 409)):
        with pytest.raises(AppError) as denied:
            await _publish(
                rows.actor,
                case.authz,
                rows.room.id,
                _wire(rows.room.id, attempt, result_id, uuid4()),
            )
        assert denied.value.status == status
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        [event] = await _events(verify, rows.room.id)
        view = await read_room_result_event(verify, rows.actor, event, authz=case.authz)
        assert view and not view.can_publish and view.assignment_id == rows.assignment.id


async def test_delayed_worker_result_stays_on_completed_physical_predecessor(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="fixed")
    rows = case.rows
    new = await next_room_attempt(db, rows)
    await db.commit()
    # The previous worker already committed a checked completion. Its publishing sweep
    # runs after the next assignment is active, possibly in the same hidden conversation.
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        [event] = await _events(verify, rows.room.id)
        assert (event.assignment_id, event.origin_id, event.audience, event.is_current) == (
            rows.assignment.id,
            rows.run.id,
            "requester",
            False,
        )
        view = await read_room_result_event(verify, rows.actor, event, authz=case.authz)
        assert view and view.id == result_id and not view.can_publish
        assert await read_room_result_event(verify, case.reader, event, authz=case.authz) is None
        assert (await verify.get_one(RoomAssignment, new.assignment.id)).status == "running"


async def test_result_replay_rechecks_policy_and_deleting_post_preserves_worker_source(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = "room-fixture@example.invalid"
    case = await _finish(db, monkeypatch, mode="per_user", answer=f"Original contact {email}")
    rows = case.rows
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    await _publish(
        rows.actor,
        case.authz,
        rows.room.id,
        _wire(rows.room.id, rows.assignment.id, result_id, uuid4()),
    )
    delete = _envelope(
        rows.room.id,
        {
            "operation": "room_delete",
            "clientRequestId": str(uuid4()),
            "messageId": str(rows.request.message_id),
            "expectedVersion": 1,
        },
    )
    await _publish(rows.actor, case.authz, rows.room.id, delete)
    await _enforce_output_policy(db, rows.actor.tenant_id)
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        preview, release = await _events(verify, rows.room.id)
        original = await verify.get_one(RoomAssignmentResult, result_id)
        assert original.body == f"Original contact {email}"
        assert (await verify.get_one(RoomMessage, rows.request.message_id)).current_version == 2
        attempt = await verify.get_one(RoomAssignment, rows.assignment.id)
        assert (attempt.status, attempt.input_version) == ("completed", 1)
        assert await read_room_result_event(verify, rows.actor, preview, authz=case.authz) is None
        shared = await read_room_result_event(verify, case.reader, release, authz=case.authz)
        assert shared and email not in shared.body and shared.body.startswith("Original contact ")


async def test_leader_discovers_protected_completed_work_and_skips_recovered_source(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await _finish(db, monkeypatch, mode="per_user")
    rows = case.rows
    monkeypatch.setattr(room_result_recovery, "_scan_after", None)
    await room_result_recovery.recover_room_results()
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        before = await verify.scalar(
            select(RoomAssignmentResult.id).where(RoomAssignmentResult.run_id == rows.run.id)
        )
        assert before is not None
        [first] = await _events(verify, rows.room.id)
        assert (first.origin_id, first.audience) == (rows.run.id, "requester")
    recover = AsyncMock(wraps=room_result_recovery.recover_room_result)
    monkeypatch.setattr(room_result_recovery, "recover_room_result", recover)
    await room_result_recovery.recover_room_results()
    recover.assert_not_awaited()
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        [after] = await verify.scalars(
            select(RoomAssignmentResult.id).where(RoomAssignmentResult.run_id == rows.run.id)
        )
        [second] = await _events(verify, rows.room.id)
        assert (after, second.id) == (before, first.id)


async def _enforce_output_policy(db: AsyncSession, tenant_id: UUID) -> None:
    tenant = await db.get_one(Tenant, tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()


async def test_root_and_answer_checks_run_with_detached_command_session_on_release_and_replay(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate import stream_text
    from app.conversation_gate.policy import Direction, GatePolicy

    case = await _finish(db, monkeypatch, mode="per_user")
    rows = case.rows
    rid = await recover_room_result(rows.actor, rows.run.id)
    assert rid is not None
    await _enforce_output_policy(db, rows.actor.tenant_id)
    wire = _wire(rows.room.id, rows.assignment.id, rid, uuid4())
    original = stream_text.inspect_text
    seen: list[str] = []
    async with tenant_session(rows.actor, maker=TestSession) as session:

        async def inspect_detached(policy: GatePolicy, text: str, *, direction: Direction) -> str:
            assert policy.mode == "enforce" and direction == "egress"
            assert not session.in_transaction()
            seen.append(text)
            return await original(policy, text, direction=direction)

        monkeypatch.setattr(stream_text, "inspect_text", inspect_detached)
        await submit_room_command(session, rows.actor, case.authz, rows.room.id, wire)
        assert seen == ["Inspect the shared draft, revision 1.", "Checked Room answer."]
        seen.clear()
        await submit_room_command(session, rows.actor, case.authz, rows.room.id, wire)
        # Even the body-free receipt links a public result; both fields must still be visible.
        assert seen == ["Inspect the shared draft, revision 1.", "Checked Room answer."]


@pytest.mark.parametrize("replay", [False, True])
async def test_committed_root_edit_invalidates_inflight_publication_proof(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, replay: bool
) -> None:
    from app.services import room_commands

    case = await _finish(db, monkeypatch, mode="per_user")
    rows, authz = case.rows, case.authz
    rid = await recover_room_result(rows.actor, rows.run.id)
    assert rid is not None
    cmd_id = uuid4()
    wire = _wire(rows.room.id, rows.assignment.id, rid, cmd_id)
    await _enforce_output_policy(db, rows.actor.tenant_id)
    if replay:
        await _publish(rows.actor, authz, rows.room.id, wire)
    edit = _envelope(
        rows.room.id,
        {
            "operation": "room_edit",
            "clientRequestId": str(uuid4()),
            "messageId": str(rows.request.message_id),
            "expectedVersion": 1,
            "text": "The root changed after the product inspected it.",
        },
    )
    lock = room_commands.lock_room_command
    changed = False
    async with tenant_session(rows.actor, maker=TestSession) as command_session:

        async def edit_before_lock(scoped: AsyncSession, actor: OrgContext, room_id: UUID) -> Room:
            nonlocal changed
            if scoped is command_session:
                assert not changed and not scoped.in_transaction()
                # A separate authenticated command commits revision 2 in the precise gap.
                await _publish(actor, authz, room_id, edit)
                changed = True
            return await lock(scoped, actor, room_id)

        monkeypatch.setattr(room_commands, "lock_room_command", edit_before_lock)
        with pytest.raises(AppError) as rejected:
            await submit_room_command(command_session, rows.actor, authz, rows.room.id, wire)
        assert changed and rejected.value.status == 404
    async with tenant_session(rows.actor, maker=TestSession) as verify:
        source_post = await verify.get_one(RoomMessage, rows.request.message_id)
        assert source_post.current_version == 2
        result = await verify.get_one(RoomAssignmentResult, rid)
        receipt = await verify.scalar(
            select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == cmd_id)
        )
        assert (receipt is not None) == replay
        assert result.approved_receipt_id == receipt
        assert result.approved_body == ("Checked Room answer." if replay else None)
        assert len(await _events(verify, rows.room.id)) == (2 if replay else 1)
