"""A terminal follow-up is a new protected user input for one existing Room task."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypedDict
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import Engine, event, func, select

from app.authz.room_execution_scope import require_room_work_actor, room_context_for_input
from app.authz.runtime import get_authz
from app.config import settings
from app.conversation_gate.room_delivery import verify_room_input
from app.database import bind_tenant
from app.dependencies import get_org_context
from app.feature_settings import CHAT_STEER, with_feature
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room import RoomAgent, RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    DetectionAction,
)
from app.services.conversation_run_state import transition_run
from app.services.tenants.versioning import bump_timestamp
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_result_grade_fixture import assert_run_output_grade
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene

__all__ = ["scene"]


class _Arguments(TypedDict):
    assignmentId: str
    text: str


@dataclass(frozen=True, slots=True)
class Started:
    attempt_id: UUID
    task_id: UUID
    request_id: UUID
    run_id: UUID
    input_id: UUID


async def _protect(scene: DirectWork, action: DetectionAction) -> None:
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        config = ConversationGateConfig(
            web_mode="enforce",
            required_detector="common",
            prohibit_original=True,
            on_detection=action,
        )
        tenant.settings = {
            **tenant.settings,
            WEB_PUBLISHED_KEY: True,
            SETTINGS_KEY: config.model_dump(mode="json"),
        }
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await db.commit()


async def _start(scene: DirectWork, client: AsyncClient) -> Started:
    accepted = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Summarize the first draft",
        recipientIds=[{"kind": "agent", "id": str(scene.agents[0].id)}],
    )
    ids = accepted.get("assignmentIds")
    assert isinstance(ids, list) and len(ids) == 1, accepted
    attempt_id = UUID(str(ids[0]))
    run_id, input_id = await _start_first_run(scene, attempt_id)
    async with TestSession() as db:
        first = await db.get_one(RoomAssignment, attempt_id)
        return Started(attempt_id, first.task_id, first.request_id, run_id, input_id)


async def _complete(scene: DirectWork, work: Started) -> None:
    async with TestSession() as db:
        await bind_tenant(db, scene.actor)
        run = await db.get_one(ConversationRun, work.run_id)
        await transition_run(db, run, "completed")
        await db.commit()
        attempt = await db.get_one(RoomAssignment, work.attempt_id, populate_existing=True)
        assert attempt.status == "completed" and attempt.is_current


@contextmanager
def _watch_writes(engine: Engine, forbidden: tuple[str, ...]) -> Iterator[set[str]]:
    inserts: set[str] = set()

    def check(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        words = statement.lstrip().split(None, 3)
        verb = words[0].upper()
        if verb == "INSERT" and words[1].upper() == "INTO":
            inserts.add(words[2].strip('"').lower())
        if verb in {"INSERT", "UPDATE", "DELETE"}:
            assert not any(raw in repr(parameters) for raw in forbidden)

    event.listen(engine, "before_cursor_execute", check)
    try:
        yield inserts
    finally:
        event.remove(engine, "before_cursor_execute", check)


async def test_terminal_followup_rehydrates_once_as_a_protected_requester_turn(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _protect(scene, "redact")
    work = await _start(scene, client)
    await _complete(scene, work)
    contacts = ("first.followup@example.invalid", "other.followup@example.invalid")
    arguments: _Arguments = {
        "assignmentId": str(work.attempt_id),
        "text": f"Add the second note for {contacts[0]}",
    }
    key = uuid4()
    async with TestSession() as observer:
        engine = observer.get_bind()
    assert isinstance(engine, Engine)
    with _watch_writes(engine, contacts) as inserted:
        receipt = await _send(client, scene, "room_followup", key, **arguments)
        assert receipt.get("workStatus") == "applied", receipt
        assert (receipt["taskId"], receipt["requestId"]) == (
            str(work.task_id),
            str(work.request_id),
        )
        assert all(part not in repr(receipt) for part in (*contacts, "Add the second note"))
        new_id = UUID(str(receipt["assignmentId"]))
        assert new_id != work.attempt_id
        assert await _send(client, scene, "room_followup", key, **arguments) == receipt
        changed = {**arguments, "text": f"Add the second note for {contacts[1]}"}
        assert await _send(client, scene, "room_followup", key, **changed) == {"http": 409}
        stale = await send(client, str(scene.room.id), "room_followup", **arguments)
        assert (stale.status_code, stale.json()["error"]["code"]) == (409, "ROOM_WORK_STALE")
    assert {"room_supplements", "room_command_receipts", "room_assignments"} <= inserted
    async with TestSession() as db:
        supplement = (await db.scalars(select(RoomSupplement))).one()
        assert (
            supplement.receipt_id,
            supplement.placement,
            supplement.assignment_id,
            supplement.task_id,
            supplement.request_id,
            supplement.member_period_id,
            supplement.requester_user_id,
        ) == (
            UUID(str(receipt["receiptId"])),
            "next_attempt",
            work.attempt_id,
            work.task_id,
            work.request_id,
            scene.period.id,
            scene.actor.user_id,
        )
        assert "Add the second note" in supplement.body and "[이메일]" in supplement.body
        assert not any(raw in supplement.body for raw in contacts)
        old = await db.get_one(RoomAssignment, work.attempt_id)
        new = await db.get_one(RoomAssignment, new_id)
        assert not old.is_current and old.status == "completed" and new.is_current
        assert old.supplement_id is None and new.supplement_id == supplement.id
        assert (new.request_id, new.task_id, new.attempt_no) == (old.request_id, old.task_id, 2)
        deliveries = list(
            await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == work.request_id))
        )
        assert len(deliveries) == 2
        new_input = next(d.input_id for d in deliveries if d.assignment_id == new_id)
        assert new_input is not None and new_input != work.input_id
        original = await db.get_one(ConversationRunInput, work.input_id)
        assert "Summarize the first draft" in repr(
            original.input_payload
        ) and "second note" not in repr(original.input_payload)
    async with TestSession() as worker:
        row = await worker.get_one(ConversationRunInput, new_input)
        context = await room_context_for_input(worker, row.id, actor=scene.actor, authz=scene.authz)
        policy = await verify_room_input(worker, context, row)
        assert policy.mode == "enforce" and policy.surface == "room_text"
        safe_input = str(row.input_payload)
        assert "Add the second note" in safe_input and "[이메일]" in safe_input
        assert all(raw not in safe_input for raw in contacts)
    successor_run, claimed_input = await _start_first_run(scene, new_id)
    assert successor_run != work.run_id and claimed_input == new_input
    async with TestSession() as db:
        await assert_run_output_grade(db, work.run_id, at_claim=True, current=True)
        await assert_run_output_grade(db, successor_run, at_claim=False, current=False)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", False)
    assert await _send(client, scene, "room_followup", key, **arguments) == receipt
    async with TestSession() as db:
        root = await db.get_one(RoomRequest, work.request_id)
        assert (root.run_count, root.auto_run_streak) == (2, 0)
        assert list(
            await db.scalars(
                select(RoomAssignmentRun.turn_kind)
                .where(RoomAssignmentRun.request_id == root.id)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        ) == ["requester", "requester"]
        period = await db.get_one(RoomMemberPeriod, scene.period.id)
        period.ended_at = datetime.now(UTC)
        await db.commit()
    replay = await send(client, str(scene.room.id), "room_followup", key=str(key), **arguments)
    assert replay.status_code == 404 and str(receipt["receiptId"]) not in replay.text


async def test_blocked_supplement_has_no_receipt_and_key_accepts_corrected_input(
    scene: DirectWork, client: AsyncClient
) -> None:
    await _protect(scene, "block")
    work = await _start(scene, client)
    await _complete(scene, work)
    key = uuid4()
    raw = "private.followup@example.invalid"
    async with TestSession() as observer:
        engine = observer.get_bind()
    assert isinstance(engine, Engine)
    with _watch_writes(engine, (raw,)):
        rejected = await send(
            client,
            str(scene.room.id),
            "room_followup",
            key=str(key),
            assignmentId=str(work.attempt_id),
            text=f"Contact {raw}",
        )
    assert (rejected.status_code, rejected.json()["error"]["code"]) == (
        422,
        "CONVERSATION_GATE_POLICY_BLOCKED",
    )
    assert raw not in rejected.text
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(RoomSupplement)) == 0
        assert (
            await db.scalar(
                select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == key)
            )
            is None
        )
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomAssignment)
                .where(RoomAssignment.request_id == work.request_id)
            )
            == 1
        )
    corrected = await _send(
        client,
        scene,
        "room_followup",
        key,
        assignmentId=str(work.attempt_id),
        text="Include the summary in the draft",
    )
    assert corrected.get("workStatus") == "applied", corrected


async def test_running_work_and_another_member_cannot_create_a_terminal_supplement(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with TestSession() as db:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, CHAT_STEER, False)
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await db.commit()
    work = await _start(scene, client)
    args: _Arguments = {"assignmentId": str(work.attempt_id), "text": "Include outstanding issues"}
    running = await send(client, str(scene.room.id), "room_followup", **args)
    assert (running.status_code, running.json()["error"]["code"]) == (
        409,
        "ROOM_FOLLOWUP_UNAVAILABLE",
    )
    await _complete(scene, work)
    manager = unit_context(OTHER_USER_ID)
    room_ref = f"room:{scene.room.id}"
    authz = direct_work_authz(
        scene.room,
        scene.agents,
        extra=tuples(
            manager.user_id,
            ("can_view", room_ref),
            ("can_manage_work", room_ref),
            ("can_request", room_ref),
            ("can_run", f"agent:{scene.agents[0].id}"),
        ),
    )
    async with TestSession() as db:
        for kind, resource_id, role in (
            ("room", scene.room.id, "manager"),
            ("agent", scene.agents[0].id, "consumer"),
        ):
            db.add(
                ResourceGrant(
                    tenant_id=manager.tenant_id,
                    org_id=manager.org_id,
                    resource_type=kind,
                    resource_id=resource_id,
                    relation=role,
                    principal_type="user",
                    principal_id=manager.user_id,
                )
            )
        await seed_confirmed_membership(db, manager.user_id, scene.room)
        await db.commit()
        _, period, agent = await require_room_work_actor(
            db, manager, scene.room.id, scene.agents[0].id, authz=authz
        )
        assert period.user_id == manager.user_id and agent.id == scene.agents[0].id
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setitem(test_app.dependency_overrides, get_org_context, lambda: manager)
    denied = await send(client, str(scene.room.id), "room_followup", **args)
    assert denied.status_code == 404 and args["text"] not in denied.text
    async with TestSession() as db:
        assert await db.scalar(select(func.count()).select_from(RoomSupplement)) == 0
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomAssignment)
                .where(RoomAssignment.request_id == work.request_id)
            )
            == 1
        )


async def test_reinvited_agent_cannot_receive_or_replay_its_previous_invitation_followups(
    scene: DirectWork, client: AsyncClient, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = scene.room
    agent_id = scene.agents[0].id
    authz = direct_work_authz(
        room,
        scene.agents,
        extra=tuples(scene.actor.user_id, ("can_manage_agents", f"room:{room.id}")),
    )
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: authz)
    work = await _start(scene, client)
    await _complete(scene, work)
    key = uuid4()
    previous: _Arguments = {
        "assignmentId": str(work.attempt_id),
        "text": "Check the selected draft",
    }
    receipt = await _send(client, scene, "room_followup", key, **previous)
    assert receipt.get("workStatus") == "applied", receipt
    current_id = UUID(str(receipt["assignmentId"]))
    run_id, input_id = await _start_first_run(scene, current_id)
    await _complete(scene, Started(current_id, work.task_id, work.request_id, run_id, input_id))

    path = f"/api/rooms/{room.id}/agents"
    removed = await client.delete(f"{path}/{agent_id}")
    assert removed.status_code == 204, removed.text
    invited = await client.post(path, json={"agent_id": str(agent_id), "role": "member"})
    assert invited.status_code == 201, invited.text
    async with TestSession() as db:
        _, period, agent = await require_room_work_actor(
            db, scene.actor, room.id, agent_id, authz=authz
        )
        assert (period.id, agent.id) == (scene.period.id, agent_id)
        attempted = await db.get_one(RoomAssignment, current_id)
        original_message_id = (await db.get_one(RoomRequest, work.request_id)).message_id
        new_membership_id = await db.scalar(
            select(RoomAgent.id).where(RoomAgent.room_id == room.id, RoomAgent.agent_id == agent_id)
        )
        assert new_membership_id is not None and new_membership_id != attempted.room_agent_id

    new = await send(
        client,
        str(room.id),
        "room_followup",
        assignmentId=str(current_id),
        text="Check the next section",
    )
    replay = await send(client, str(room.id), "room_followup", key=str(key), **previous)
    retry_id = uuid4()
    retry = await send(
        client,
        str(room.id),
        "room_retry",
        key=str(retry_id),
        assignmentId=str(current_id),
        messageId=str(original_message_id),
        expectedVersion=1,
    )
    assert new.status_code == replay.status_code == retry.status_code == 404
    assert str(receipt["receiptId"]) not in replay.text
    async with TestSession() as db:
        assignments = list(
            await db.scalars(
                select(RoomAssignment)
                .where(RoomAssignment.request_id == work.request_id)
                .order_by(RoomAssignment.attempt_no)
            )
        )
        assert [(row.id, row.status, row.is_current) for row in assignments] == [
            (work.attempt_id, "completed", False),
            (current_id, "completed", True),
        ]
        assert [row.receipt_id for row in await db.scalars(select(RoomSupplement))] == [
            UUID(str(receipt["receiptId"]))
        ]
        assert (await db.get_one(RoomRequest, work.request_id)).run_count == 2
        assert (
            await db.scalar(
                select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == retry_id)
            )
            is None
        )
        assert (
            await db.scalar(
                select(RoomWorkCommand.id).where(RoomWorkCommand.client_request_id == retry_id)
            )
            is None
        )
