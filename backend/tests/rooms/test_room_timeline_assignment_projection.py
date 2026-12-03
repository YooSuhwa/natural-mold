"""Work cards use signed inputs, event-time state and the viewer's current authority."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.config import settings
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.message_event import MessageEvent
from app.models.organization_group import Group, GroupMember
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomMessage
from app.models.room_work_command import RoomWorkCommand
from app.services import room_file_objects
from app.services.room_commands import submit_room_command
from app.services.room_file_publications import register_file, revoke_file
from app.services.room_timeline_assignments import (
    authorize_assignment_detail,
    project_assignment,
    project_item,
    project_result,
)
from app.services.room_timeline_projection import project_room_event
from app.services.room_timeline_scope import timeline_scope
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_result_publication import _envelope
from tests.rooms.test_room_work_audience import add_reader
from tests.rooms.timeline_work_fixture import admit_room_execution_text


def _event(rows: ExecutionRows, **change: object) -> RoomEvent:
    values = {
        "tenant_id": rows.actor.tenant_id,
        "org_id": rows.actor.org_id,
        "room_id": rows.room.id,
        "assignment_id": rows.assignment.id,
        "request_id": rows.request.id,
        "kind": "assignment.status",
        "origin_kind": "assignment",
        "origin_id": rows.assignment.id,
        "object_version": 3,
        "attempt_no": rows.assignment.attempt_no,
        "is_current": True,
        "status": rows.assignment.status,
        "wait_reason": None,
        "seq": 57,
        "ordinal": 3,
        "frame": 0,
        "audience": "room",
        "created_at": datetime.now(UTC),
    }
    return RoomEvent(**{**values, **change})


async def test_public_attempt_history_and_private_approval_use_independent_current_rights(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True, identity_mode="per_user")
    await admit_room_execution_text(db, rows)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{reader.user_id}", verb, f"room:{rows.room.id}")
            for verb in ("can_view", "can_post", "can_manage_work")
        ],
    )
    own = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    other = await timeline_scope(db, reader, room_id=rows.room.id, authz=service)
    event = _event(rows)
    historical = await project_assignment(
        db, reader, other, _event(rows, status="queued", object_version=1)
    )
    assert (
        historical is not None
        and historical.status == "queued"
        and historical.version == 1
        and not historical.can_cancel
    )
    manager = await project_assignment(db, reader, other, event)
    assert (
        manager
        and manager.can_cancel
        and not manager.detail_allowed
        and manager.wait_reason is None
    )
    assert manager.assignee == other.directory.author("agent", rows.agent.id)
    roster_entry = other.directory.get("agent", rows.agent.id)
    assert roster_entry is not None
    assert not roster_entry.can_request
    assert rows.approval is not None
    approval = _event(
        rows,
        kind="approval.status",
        origin_kind="approval",
        origin_id=rows.approval.id,
        audience="requester",
        recipient_user_id=rows.actor.user_id,
        status="pending",
        wait_reason="approval",
    )
    assert await project_item(db, reader, other, approval) is None
    wait = await project_item(db, rows.actor, own, approval)
    assert wait and wait.kind == "wait" and wait.status == "pending" and wait.id == rows.approval.id
    assert wait.body is None
    private_card = _event(
        rows, audience="requester", recipient_user_id=rows.actor.user_id, wait_reason="approval"
    )
    own_card = await project_assignment(db, rows.actor, own, private_card)
    assert (
        own_card
        and own_card.detail_allowed
        and own_card.wait_reason == "approval"
        and own_card.can_cancel
    )
    dumped = own_card.model_dump_json()
    assert all(
        str(value) not in dumped for value in (rows.run.id, rows.binding.id, rows.conversation.id)
    )
    assert (
        await project_item(
            db,
            rows.actor,
            own,
            _event(
                rows,
                kind="approval.status",
                origin_kind="approval",
                origin_id=uuid4(),
                audience="requester",
                recipient_user_id=rows.actor.user_id,
                status="pending",
            ),
        )
        is None
    )
    with pytest.raises(AppError, match="룸"):
        await authorize_assignment_detail(db, reader, rows.room.id, rows.assignment.id, service)
    rows.period.ended_at = datetime.now(UTC)
    await db.flush()
    [later] = await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    fresh = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    assert fresh.period_id == later.id
    assert await project_item(db, rows.actor, fresh, approval) is None
    assert await project_assignment(db, rows.actor, fresh, private_card) is None
    coarse = await project_assignment(db, rows.actor, fresh, event)
    assert coarse and not coarse.detail_allowed and not coarse.can_cancel


async def test_only_signed_visible_input_can_show_attempt_or_admit_a_newer_retry(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    service = direct_work_authz(rows.room, [rows.agent])
    scope = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    event = _event(rows)
    assert await project_assignment(db, rows.actor, scope, event) is None
    await admit_room_execution_text(db, rows)
    initial = await project_assignment(db, rows.actor, scope, event)
    assert initial and initial.detail_allowed and initial.can_cancel and not initial.can_retry
    digest = await authorize_assignment_detail(
        db, rows.actor, rows.room.id, rows.assignment.id, service
    )
    revision = await admit_room_execution_text(db, rows, version=2)
    edited = await project_assignment(db, rows.actor, scope, event)
    assert edited and edited.can_retry
    command = RoomWorkCommand(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        expected_assignment_id=rows.assignment.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        actor_user_id=rows.actor.user_id,
        client_request_id=uuid4(),
        operation="retry",
        status="ready",
        snapshot={},
    )
    db.add(command)
    await db.flush()
    pending = await project_assignment(db, rows.actor, scope, event)
    assert pending and not pending.can_retry
    assert digest == await authorize_assignment_detail(
        db, rows.actor, rows.room.id, rows.assignment.id, service
    )
    origin = (
        await db.scalars(
            select(RoomEvent).where(
                RoomEvent.origin_id == revision.receipt_id,
                RoomEvent.kind == "message.edited",
            )
        )
    ).one()
    origin.audience, origin.recipient_user_id = "requester", rows.actor.user_id
    await db.flush()
    assert await project_assignment(db, rows.actor, scope, event) is None
    origin.audience, origin.recipient_user_id = "room", None
    revision.body = "unsigned substitution"
    await db.flush()
    assert await project_assignment(db, rows.actor, scope, event) is None
    with pytest.raises(AppError) as denied:
        await authorize_assignment_detail(db, rows.actor, rows.room.id, rows.assignment.id, service)
    assert denied.value.status == 404
    assert (
        await project_assignment(db, rows.actor, replace(scope, assignment_id=uuid4()), event)
        is None
    )


async def test_only_the_released_result_revision_becomes_an_agent_message(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, identity_mode="per_user")
    revision = await admit_room_execution_text(db, rows)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{rows.room.id}")],
    )
    own = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    other = await timeline_scope(db, reader, room_id=rows.room.id, authz=service)
    rows.assignment.status = "completed"
    rows.run.status, rows.run.is_active = "completed", False
    trace = MessageEvent(
        conversation_id=rows.conversation.id, assistant_msg_id=str(rows.run.id), events=[]
    )
    db.add(trace)
    await db.flush()
    result = RoomAssignmentResult(
        room_id=rows.room.id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        request_id=rows.request.id,
        assignment_id=rows.assignment.id,
        run_id=rows.run.id,
        conversation_id=rows.conversation.id,
        trace_id=trace.id,
        ordinal=3,
        frame=0,
        version=1,
        body="Requester review copy",
        source_policy_version=own.policy.version,
        policy_version=own.policy.version,
        policy_semantic_digest=revision.policy_semantic_digest,
        detector_version=own.policy.detector_version,
        was_room_safe=False,
    )
    db.add(result)
    await db.flush()
    preview = _event(
        rows,
        kind="result.published",
        origin_kind="run",
        origin_id=rows.run.id,
        ordinal=3,
        frame=0,
        object_version=1,
        audience="requester",
        recipient_user_id=rows.actor.user_id,
        policy_version=own.policy.version,
    )
    private = await project_result(db, rows.actor, own, preview)
    assert private is not None
    item, message = private
    assert (item.id, item.version, item.body, item.can_publish, item.message_id, message) == (
        result.id,
        1,
        "Requester review copy",
        True,
        None,
        None,
    )
    assert await project_result(db, reader, other, preview) is None
    forged = _event(
        rows,
        kind="result.published",
        origin_kind="run",
        origin_id=rows.run.id,
        ordinal=3,
        frame=0,
        object_version=1,
        policy_version=own.policy.version,
    )
    assert await project_result(db, reader, other, forged) is None
    message_row = await db.get_one(RoomMessage, rows.request.message_id)
    receipt = RoomCommandReceipt(
        id=uuid4(),
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        member_period_id=rows.period.id,
        actor_user_id=rows.actor.user_id,
        command_id=uuid4(),
        operation="room_publish",
        digest_version="tenant-hmac-v1:test",
        request_digest="a" * 64,
        result={
            "resultId": str(result.id),
            "requestId": str(rows.request.id),
            "assignmentId": str(rows.assignment.id),
            "threadId": str(message_row.thread_id),
        },
    )
    db.add(receipt)
    await db.flush()
    result.approved_receipt_id = receipt.id
    result.approved_body = "Approved public copy"
    result.approved_policy_version = own.policy.version
    await db.flush()
    released = _event(
        rows,
        kind="result.published",
        origin_kind="publication",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        object_version=1,
        policy_version=own.policy.version,
    )
    visible = await project_result(db, reader, other, released)
    assert visible is not None
    published, final = visible
    assert final is not None
    assert (
        published.id,
        published.version,
        published.message_id,
        published.body,
        published.can_publish,
    ) == (result.id, 2, result.id, result.approved_body, False)
    assert (final.id, final.version, final.body, final.assignment_id) == (
        result.id,
        1,
        result.approved_body,
        rows.assignment.id,
    )
    assert all(
        str(value) not in final.model_dump_json()
        for value in (rows.run.id, trace.id, rows.conversation.id)
    )
    assert await project_result(db, rows.actor, own, preview) is None
    revision.body = "source no longer admitted"
    await db.flush()
    detached = await project_result(db, reader, other, released)
    assert detached is not None
    detached_item, detached_message = detached
    assert detached_message is not None
    assert (
        detached_item.body,
        detached_item.assignment_id,
        detached_message.thread_id,
        detached_message.assignment_id,
    ) == (result.approved_body, None, result.id, None)
    frames = await project_room_event(db, reader, other, released)
    assert [frame for frame in frames if frame["type"] == "TEXT_MESSAGE_START"] == [
        {"type": "TEXT_MESSAGE_START", "messageId": str(result.id), "role": "assistant"}
    ]
    assert (
        await project_result(
            db, rows.actor, replace(own, assignment_id=rows.assignment.id), released
        )
        is None
    )
    assert (
        await project_item(
            db,
            reader,
            other,
            _event(rows, kind="file.published", origin_kind="room_file_version", origin_id=uuid4()),
        )
        is None
    )


async def test_public_file_projection_reads_only_the_retained_version_and_drops_it_after_revoke(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    rows = await seed_unit_room_execution(db)
    await db.commit()
    room_id = rows.room.id
    actor = rows.actor
    obj = f"room:{room_id}"
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[(f"user:{actor.user_id}", perm, obj) for perm in ("can_edit_room", "can_revoke")],
    )
    scope = await timeline_scope(db, actor, room_id=room_id, authz=service)
    view, _ = await register_file(
        db,
        actor,
        room_id=room_id,
        command_id=uuid4(),
        filename="review.txt",
        media_type="text/plain",
        content=b"Check the reviewed paragraph.",
        authz=service,
    )
    published = await db.scalar(
        select(RoomEvent).where(RoomEvent.room_id == room_id, RoomEvent.kind == "file.published")
    )
    assert published is not None
    item = await project_item(db, actor, scope, published)
    assert item is not None
    assert (item.id, item.file_version_id, item.version, item.name, item.sha256) == (
        view.id,
        view.id,
        view.version,
        view.name,
        view.sha256,
    )
    assert item.assignment_id is None
    assert item.body is None
    assert await project_item(db, actor, replace(scope, assignment_id=uuid4()), published) is None
    await revoke_file(
        db, actor, room_id=room_id, version_id=view.id, command_id=uuid4(), authz=service
    )
    assert await project_item(db, actor, scope, published) is None


async def test_withdrawn_post_retains_current_stop_control_without_private_work_or_retry(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    revision = await admit_room_execution_text(db, rows)
    await db.commit()
    room_id, message_id, assignment_id = rows.room.id, rows.request.message_id, rows.assignment.id
    actor = rows.actor
    service = direct_work_authz(rows.room, [rows.agent])
    await bind_request_authz(service)
    command = _envelope(
        room_id,
        {
            "operation": "room_delete",
            "clientRequestId": str(uuid4()),
            "messageId": str(message_id),
            "expectedVersion": revision.version,
        },
    )
    event = _event(rows)
    await submit_room_command(db, actor, service, room_id, command)
    scope = await timeline_scope(db, actor, room_id=room_id, authz=service)
    coarse = await project_assignment(db, actor, scope, event)
    assert coarse is not None
    assert (
        coarse.status,
        coarse.can_cancel,
        coarse.detail_allowed,
        coarse.can_retry,
        coarse.can_publish,
    ) == ("waiting", True, False, False, False)
    assert coarse.wait_reason is None
    with pytest.raises(AppError) as hidden:
        await authorize_assignment_detail(db, actor, room_id, assignment_id, service)
    assert hidden.value.status == 404


async def test_detail_cursor_changes_when_only_the_shared_agents_group_membership_is_reissued(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(
        db, agent_owner_id=OTHER_USER_ID, identity_mode="per_user"
    )
    await admit_room_execution_text(db, rows)
    group = Group(tenant_id=rows.actor.tenant_id, org_id=rows.actor.org_id, name="Reviewers")
    db.add(group)
    await db.flush()
    shared = {"tenant_id": rows.actor.tenant_id, "org_id": rows.actor.org_id}
    member = GroupMember(
        **shared,
        group_id=group.id,
        user_id=rows.actor.user_id,
        added_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add_all(
        [
            member,
            ResourceGrant(
                **shared,
                resource_type="agent",
                resource_id=rows.agent.id,
                principal_type="group",
                principal_id=group.id,
                relation="consumer",
            ),
        ]
    )
    await db.flush()
    service = direct_work_authz(rows.room, [rows.agent])

    async def detail() -> str:
        return await authorize_assignment_detail(
            db, rows.actor, rows.room.id, rows.assignment.id, service
        )

    original = await detail()
    await db.delete(member)
    await db.flush()
    with pytest.raises(AppError) as denied:
        await detail()
    assert denied.value.status == 404
    db.add(
        GroupMember(
            **shared, group_id=group.id, user_id=rows.actor.user_id, added_at=datetime.now(UTC)
        )
    )
    await db.flush()
    assert await detail() != original


async def test_historical_file_can_be_published_while_only_current_recipient_can_follow_up(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hashlib import sha256

    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.models.room_file import RoomFileCandidate, RoomFileObject
    from app.services.room_file_publications import publish_candidate
    from tests.rooms.room_execution_fixture import next_room_attempt

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    rows = await seed_unit_room_execution(db)
    await admit_room_execution_text(db, rows)
    viewer = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, viewer)
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{viewer.user_id}", perm, f"room:{rows.room.id}")
            for perm in ("can_view", "can_post", "can_manage_work")
        ],
    )
    own = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    other = await timeline_scope(db, viewer, room_id=rows.room.id, authz=service)
    rows.assignment.status, rows.assignment.wait_reason = "completed", None
    await db.flush()
    live = await project_assignment(db, rows.actor, own, _event(rows))
    assert live and live.can_followup and not live.can_publish
    manager = await project_assignment(db, viewer, other, _event(rows))
    assert manager and not manager.can_followup and not manager.can_publish
    data = b"Reviewed first revision"
    scope = {
        "tenant_id": rows.actor.tenant_id,
        "org_id": rows.actor.org_id,
        "room_id": rows.room.id,
    }
    obj = RoomFileObject(**scope, cleanup_after=datetime.now(UTC) + timedelta(days=1))
    db.add(obj)
    await db.flush()
    await store.put_bytes(room_file_objects.object_key(obj), data)
    file = RoomFileCandidate(
        **scope,
        file_id=uuid4(),
        version=1,
        object_id=obj.id,
        name="first.txt",
        media_type="text/plain",
        assignment_id=rows.assignment.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        run_id=rows.run.id,
        conversation_id=rows.conversation.id,
        member_period_id=rows.period.id,
        requester_id=rows.actor.user_id,
        sha256=sha256(data).hexdigest(),
        byte_size=len(data),
        policy_version=own.policy.version,
        detector_version=own.policy.detector_version,
        policy_semantics=room_policy_semantic_digest(own.policy),
    )
    db.add(file)
    await db.flush()
    await next_room_attempt(db, rows)
    previous = _event(rows, is_current=False)
    historical = await project_assignment(db, rows.actor, own, previous)
    assert historical and historical.can_publish and not historical.can_followup
    manager = await project_assignment(db, viewer, other, previous)
    assert manager and not manager.can_publish
    published, fresh = await publish_candidate(
        db,
        rows.actor,
        room_id=rows.room.id,
        candidate_id=file.id,
        expected_sha256=file.sha256,
        command_id=uuid4(),
        authz=service,
    )
    assert fresh and published.sha256 == sha256(data).hexdigest()
    after = await project_assignment(db, rows.actor, own, previous)
    assert after and not after.can_publish


@pytest.mark.parametrize(("placement", "work_status"), [("running", "waiting"), ("held", "held")])
async def test_only_original_recipient_sees_undelivered_supplement_for_the_checked_attempt(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    placement: Literal["running", "held"],
    work_status: str,
) -> None:
    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.models.room_supplement import RoomSupplement
    from app.services.room_followup_review import mark_followup_review, project_followup_reviews
    from app.services.room_timeline_observation import encode_group

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    await admit_room_execution_text(db, rows)
    reader = unit_context(OTHER_USER_ID)
    await add_reader(db, rows, reader)
    service = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{rows.room.id}")],
    )
    own = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    other = await timeline_scope(db, reader, room_id=rows.room.id, authz=service)
    scope = {
        "tenant_id": rows.actor.tenant_id,
        "org_id": rows.actor.org_id,
        "room_id": rows.room.id,
    }
    receipt = RoomCommandReceipt(
        **scope,
        actor_user_id=rows.actor.user_id,
        member_period_id=rows.period.id,
        command_id=uuid4(),
        operation="room_followup",
        digest_version="tenant-hmac-v1:fixture",
        request_digest="b" * 64,
        result={
            "assignmentId": str(rows.assignment.id),
            "requestId": str(rows.request.id),
            "taskId": str(rows.task.id),
            "workStatus": work_status,
        },
    )
    db.add(receipt)
    await db.flush()
    supplement = RoomSupplement(
        **scope,
        assignment_id=rows.assignment.id,
        task_id=rows.task.id,
        request_id=rows.request.id,
        requester_user_id=rows.actor.user_id,
        member_period_id=rows.period.id,
        receipt_id=receipt.id,
        sequence_no=1,
        placement=placement,
        interrupt_set_digest="d" * 64 if placement == "held" else None,
        source_run_id=rows.run.id,
        source_input_id=rows.input.id,
        body="Requester-only follow-up instruction",
        body_digest="c" * 64,
        policy_version=own.policy.version,
        policy_semantic_digest=room_policy_semantic_digest(own.policy),
        detector_version=own.policy.detector_version,
    )
    db.add(supplement)
    await db.flush()
    event = _event(
        rows,
        kind="supplement.review_required",
        origin_kind="supplement",
        origin_id=supplement.id,
        ordinal=1,
        frame=0,
        object_version=1,
        audience="requester",
        recipient_user_id=rows.actor.user_id,
        policy_version=own.policy.version,
        status="needs_review",
    )
    assert await project_item(db, rows.actor, own, event) is None
    await mark_followup_review(
        db, assignment_id=rows.assignment.id, source_run_id=rows.run.id, placement=placement
    )
    # The background worker can use a different active organization member as its DB context.
    assert await project_followup_reviews(db, reader, rows.room.id, limit=5) == 1
    assert await project_followup_reviews(db, reader, rows.room.id, limit=5) == 0
    stored = (
        await db.scalars(
            select(RoomEvent).where(
                RoomEvent.kind == "supplement.review_required", RoomEvent.origin_id == supplement.id
            )
        )
    ).one()
    item = await project_item(db, rows.actor, own, stored)
    assert item is not None
    assert item.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "kind": "supplement",
        "id": str(supplement.id),
        "version": 1,
        "status": "needs_review",
        "assignmentId": str(rows.assignment.id),
    }
    correct_receipt = dict(receipt.result or {})
    receipt.result = {
        **correct_receipt,
        "workStatus": "held" if placement == "running" else "waiting",
    }
    await db.flush()
    assert await project_item(db, rows.actor, own, stored) is None
    receipt.result = {**correct_receipt, "assignmentId": str(uuid4())}
    await db.flush()
    assert await project_item(db, rows.actor, own, stored) is None
    receipt.result = correct_receipt
    await db.flush()
    group = await project_room_event(db, reader, other, stored)
    assert group == []
    assert encode_group(reader, other, stored, group) is None
    event.audience, event.recipient_user_id = "room", None
    group = await project_room_event(db, reader, other, event)
    assert group == []
    assert encode_group(reader, other, event, group) is None
    event.audience = "requester"
    event.recipient_user_id = reader.user_id
    assert await project_item(db, reader, other, event) is None
    event.recipient_user_id = rows.actor.user_id
    rows.period.ended_at = datetime.now(UTC)
    await db.flush()
    await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    rejoined = await timeline_scope(db, rows.actor, room_id=rows.room.id, authz=service)
    assert await project_item(db, rows.actor, rejoined, event) is None
