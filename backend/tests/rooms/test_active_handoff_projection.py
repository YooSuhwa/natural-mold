"""The office projects the requester's pinned handoff without choosing a newer result."""

import hashlib
from collections.abc import Callable
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.runtime import get_authz
from app.chat_recovery.fence import claim_run_owner
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_instructions import HANDOFF, read_run_instructions
from app.conversation_gate.room_text import read_room_text_policy
from app.models.agent import Agent
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_journal import RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.services import room_file_objects, room_handoffs
from app.services.room_active_assignments import active_assignments, read_office_collaboration
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_handoffs import handoff_text
from app.services.room_result_projection import resolve_public_result_reply
from app.services.room_result_recovery import recover_room_result
from app.services.room_timeline_assignments import project_assignment
from app.services.room_timeline_projection import project_room_event
from app.services.room_timeline_scope import timeline_scope
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_commands import advance_room_work_command
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.office_fixture import enable_office
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene
from tests.rooms.test_room_supplement_result_source import _finish, _Physical

__all__ = ["scene"]


async def _published(
    client: AsyncClient, scene: DirectWork, agent_id: UUID, *, files: tuple[str, ...] = ()
) -> tuple[RoomAssignment, RoomAssignmentResult]:
    receipt = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Prepare a handoff document",
        recipientIds=[{"kind": "agent", "id": str(agent_id)}],
        fileVersionIds=list(files),
    )
    assignments = receipt["assignmentIds"]
    assert isinstance(assignments, list) and len(assignments) == 1
    return await _finish_and_publish(client, scene, UUID(assignments[0]))


async def _finish_run(
    client: AsyncClient, scene: DirectWork, assignment_id: UUID, *, handed_off: bool = False
) -> UUID:
    run_id, _ = await _start_first_run(scene, assignment_id)
    async with TestSession() as db:
        context = await room_context_for_run(db, run_id, actor=scene.actor, authz=scene.authz)
        instructions = await read_run_instructions(db, context)
        if handed_off:
            assert instructions == HANDOFF
        else:
            assert instructions is None
        policy = await read_room_text_policy(db, context.tenant_id)
        run = await db.get_one(ConversationRun, run_id)
        fence = claim_run_owner(run, "handoff-test-worker")
        await db.commit()
    source, _ = await _finish(_Physical(scene, client, context, run_id, policy, fence), ["answer"])
    assert source is not None
    return run_id


async def _finish_and_publish(
    client: AsyncClient, scene: DirectWork, assignment_id: UUID, *, handed_off: bool = False
) -> tuple[RoomAssignment, RoomAssignmentResult]:
    run_id = await _finish_run(client, scene, assignment_id, handed_off=handed_off)
    result_id = await recover_room_result(scene.actor, run_id)
    assert result_id is not None
    async with TestSession() as db:
        result = await db.get_one(RoomAssignmentResult, result_id)
    if not result.was_room_safe:
        release = await _send(
            client,
            scene,
            "room_publish",
            uuid4(),
            assignmentId=str(assignment_id),
            resultId=str(result_id),
            expectedVersion=result.version,
        )
        assert release["resultId"] == str(result_id)
    async with TestSession() as db:
        return await db.get_one(RoomAssignment, assignment_id), await db.get_one(
            RoomAssignmentResult, result_id
        )


async def _private_answer(scene: DirectWork, client: AsyncClient) -> tuple[UUID, UUID]:
    agent = scene.agents[0]
    async with TestSession() as db:
        (await db.get_one(Agent, agent.id)).identity_mode = "per_user"
        await enable_office(db, scene.actor.tenant_id)
        await db.commit()
    receipt = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Prepare a private preview",
        recipientIds=[{"kind": "agent", "id": str(agent.id)}],
    )
    assignments = receipt["assignmentIds"]
    assert isinstance(assignments, list) and len(assignments) == 1
    assignment_id = UUID(assignments[0])
    run_id = await _finish_run(client, scene, assignment_id)
    return assignment_id, run_id


async def test_unprojected_completion_already_delivers_the_requesters_preview(
    scene: DirectWork, client: AsyncClient, room_share_sessions: None
) -> None:
    assignment_id, run_id = await _private_answer(scene, client)
    assert await recover_room_result(scene.actor, run_id)
    room_id = scene.room.id
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, room_id)
        completions = list(
            await db.scalars(
                select(RoomEvent)
                .where(
                    RoomEvent.room_id == room_id,
                    RoomEvent.assignment_id == assignment_id,
                    RoomEvent.kind == "assignment.status",
                    RoomEvent.status == "completed",
                )
                .order_by(RoomEvent.seq)
            )
        )
        assert [e.audience for e in completions] == ["room", "requester"]
        scope = await timeline_scope(db, scene.actor, room_id=room_id, authz=scene.authz)
        fresh = await project_room_event(db, scene.actor, scope, completions[-1])
        content = fresh[0]["content"]
        assert isinstance(content, dict) and content["canPublish"] is True


async def test_late_preview_refreshes_only_its_requesters_publish_control(
    scene: DirectWork, client: AsyncClient, room_share_sessions: None
) -> None:
    assignment_id, run_id = await _private_answer(scene, client)
    room_id = scene.room.id
    status = select(RoomEvent).where(
        RoomEvent.room_id == room_id,
        RoomEvent.assignment_id == assignment_id,
        RoomEvent.kind == "assignment.status",
        RoomEvent.status == "completed",
    )
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, room_id)
        event = (await db.scalars(status.where(RoomEvent.audience == "requester"))).one()
        scope = await timeline_scope(db, scene.actor, room_id=room_id, authz=scene.authz)
        first = await project_assignment(db, scene.actor, scope, event)
        assert first and first.detail_allowed and not first.can_publish
        last = event.seq
        completions = list(await db.scalars(status.order_by(RoomEvent.seq)))
        sent = [await project_room_event(db, scene.actor, scope, e) for e in completions]
        assert all(frames for frames in sent)
        await db.commit()

    result_id = await recover_room_result(scene.actor, run_id)
    assert result_id is not None
    assert await recover_room_result(scene.actor, run_id) == result_id
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, room_id)
        changes = list(await db.scalars(status.where(RoomEvent.seq > last)))
        assert len(changes) == 1
        update = changes[0]
        assert update.audience == "requester" and update.recipient_user_id == scene.actor.user_id
        scope = await timeline_scope(db, scene.actor, room_id=room_id, authz=scene.authz)
        again = list(await db.scalars(status.where(RoomEvent.seq <= last).order_by(RoomEvent.seq)))
        assert [await project_room_event(db, scene.actor, scope, e) for e in again] == sent
        updated = await project_room_event(db, scene.actor, scope, update)
        content = updated[0]["content"]
        assert isinstance(content, dict) and content["canPublish"] is True
        card = await project_assignment(db, scene.actor, scope, again[-1])
        assert card and card.can_publish
        fresh = await project_assignment(db, scene.actor, scope, update)
        assert fresh and fresh.can_publish and fresh.version > first.version
        assert (fresh.id, fresh.status, fresh.attempt_no) == (
            first.id,
            first.status,
            first.attempt_no,
        )


async def test_office_only_returns_the_authorized_pinned_result_and_material(
    scene: DirectWork,
    client: AsyncClient,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    room_share_sessions: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first, second = scene.agents
    async with TestSession() as db:
        (await db.get_one(Agent, first.id)).identity_mode = "per_user"
        await enable_office(db, scene.actor.tenant_id)
    request_policy = direct_work_authz(
        scene.room, scene.agents, extra=allow(("can_edit_room", f"room:{scene.room.id}"))
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: request_policy)
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    base = f"/api/rooms/{scene.room.id}"
    csrf = await _authorize_client(raw_client, scene.actor)
    content = b"Published input for the handoff"
    uploaded = await raw_client.post(
        f"{base}/files",
        headers={
            "Content-Type": "text/plain",
            "X-Room-Filename": "source.txt",
            "X-Client-Request-Id": str(uuid4()),
            "X-CSRF-Token": csrf,
        },
        content=content,
    )
    assert uploaded.status_code == 201, uploaded.text
    version_id = uploaded.json()["id"]
    predecessor, primary = await _published(client, scene, first.id, files=(version_id,))
    _, material = await _published(client, scene, second.id)
    handoff = {
        "purpose": "review",
        "resultId": str(primary.id),
        "version": primary.version,
        "materials": [{"resultId": str(material.id), "version": material.version}],
    }
    for wrong in (
        {**handoff, "version": primary.version + 1},
        {**handoff, "materials": [{"resultId": str(material.id), "version": material.version + 1}]},
    ):
        rejected = await _send(
            client,
            scene,
            "room_assign",
            uuid4(),
            taskId=str(predecessor.task_id),
            expectedAssignmentId=str(predecessor.id),
            agentId=str(second.id),
            handoff=wrong,
        )
        assert rejected == {"http": 404}
    receipt = await _send(
        client,
        scene,
        "room_assign",
        uuid4(),
        taskId=str(predecessor.task_id),
        expectedAssignmentId=str(predecessor.id),
        agentId=str(second.id),
        handoff=handoff,
    )
    assert receipt["workStatus"] in ("applied", "stopping"), receipt
    reader = unit_context(OTHER_USER_ID)
    authz = direct_work_authz(
        scene.room,
        scene.agents,
        extra=[(f"user:{reader.user_id}", "can_view", f"room:{scene.room.id}")],
    )
    async with TestSession() as db:
        command = (
            await db.scalars(
                select(RoomWorkCommand).where(
                    RoomWorkCommand.client_request_id == UUID(str(receipt["clientRequestId"]))
                )
            )
        ).one()
        await advance_room_work_command(db, command.id, authz=scene.authz)
        assert command.status == "applied"
        db.add(
            ResourceGrant(
                tenant_id=reader.tenant_id,
                org_id=reader.org_id,
                resource_type="room",
                resource_id=scene.room.id,
                relation="member",
                principal_type="user",
                principal_id=reader.user_id,
            )
        )
        await seed_confirmed_membership(db, reader.user_id, scene.room)
        await project_room_statuses(db, scene.actor, scene.room.id)
        await db.commit()
        successor = (
            await db.scalars(
                select(RoomAssignment).where(
                    RoomAssignment.task_id == predecessor.task_id, RoomAssignment.attempt_no == 2
                )
            )
        ).one()
        for actor in (scene.actor, reader):
            scope = await timeline_scope(db, actor, room_id=scene.room.id, authz=authz)
            [plain] = (await active_assignments(db, actor, scope)).items
            [active] = (
                await active_assignments(db, actor, scope, include_collaboration=True)
            ).items
            assert active.assignment_id == plain.assignment_id == successor.id
            assert "collaboration" not in plain.model_dump(exclude_none=True)
            wire = active.model_dump(mode="json", by_alias=True, exclude_none=True)
            if actor == scene.actor:
                assert wire["collaboration"] == {
                    "requestId": str(predecessor.request_id),
                    "handoff": handoff,
                }
            else:
                assert "collaboration" not in wire

    completed, _ = await _finish_and_publish(client, scene, successor.id, handed_off=True)
    assert completed.status == "completed"
    revoked = direct_work_authz(scene.room, [first])
    async with TestSession() as db:
        await project_room_statuses(db, scene.actor, scene.room.id)
        await db.commit()
        for actor, policy, may_read_handoff in (
            (scene.actor, authz, True),
            (scene.actor, revoked, False),
            (reader, authz, False),
        ):
            scope = await timeline_scope(db, actor, room_id=scene.room.id, authz=policy)
            assert not (await active_assignments(db, actor, scope)).items
            history = await read_office_collaboration(db, actor, scope, (successor.id,))
            [work] = history.assignments
            assert work.id == successor.id and work.status == "completed"
            assert work.detail_allowed is may_read_handoff
            wire = work.model_dump(mode="json", by_alias=True, exclude_none=True)
            request_policy = policy
            await bind_request_authz(policy)
            await _authorize_client(raw_client, actor)
            response = await raw_client.get(
                f"{base}/office-collaboration", params={"assignment_ids": str(successor.id)}
            )
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            assert response.json()["assignments"] == [wire]
            if may_read_handoff:
                assert wire["handoff"] == handoff
            else:
                assert "handoff" not in wire
                assert str(material.id) not in str(wire)
            for result in (primary, material):
                visible = await resolve_public_result_reply(
                    db, actor, scene.room.id, result.id, authz=policy
                )
                assert visible is not None and visible.version == result.version
            source_file = await raw_client.get(f"{base}/files/{version_id}/preview")
            assert source_file.status_code == 200, source_file.text
            assert source_file.content == content


async def _accepted_handoff(
    client: AsyncClient,
    scene: DirectWork,
    purpose: str,
    wording: Callable[[str, list[str]], str],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[UUID, UUID]:
    first, second = scene.agents
    predecessor, primary = await _published(client, scene, first.id)
    _, material = await _published(client, scene, second.id)
    with monkeypatch.context() as patch:
        patch.setattr(room_handoffs, "handoff_text", lambda kind, bodies, *_: wording(kind, bodies))
        receipt = await _send(
            client,
            scene,
            "room_assign",
            uuid4(),
            taskId=str(predecessor.task_id),
            expectedAssignmentId=str(predecessor.id),
            agentId=str(second.id),
            handoff={
                "purpose": purpose,
                "resultId": str(primary.id),
                "version": primary.version,
                "materials": [{"resultId": str(material.id), "version": material.version}],
            },
        )
        async with TestSession() as db:
            command = (
                await db.scalars(
                    select(RoomWorkCommand).where(
                        RoomWorkCommand.client_request_id == UUID(str(receipt["clientRequestId"]))
                    )
                )
            ).one()
            await advance_room_work_command(db, command.id, authz=scene.authz)
            assert command.status == "applied" and command.result_assignment_id is not None
            assignment_id = command.result_assignment_id
            await db.commit()
        async with TestSession() as db:
            delivery = await dispatch_room_assignment(db, assignment_id, authz=scene.authz)
            assert delivery.status == "accepted" and delivery.input_id is not None
            await db.commit()
            return assignment_id, delivery.input_id


def _earlier_text(purpose: str, bodies: list[str]) -> str:
    return handoff_text(purpose, bodies, room_handoffs._EARLIER_PURPOSES)


@pytest.mark.parametrize("purpose", room_handoffs._EARLIER_PURPOSES)
async def test_a_handoff_that_waited_through_a_change_of_wording_still_runs(
    scene: DirectWork,
    client: AsyncClient,
    room_share_sessions: None,
    monkeypatch: pytest.MonkeyPatch,
    purpose: str,
) -> None:
    assignment_id, input_id = await _accepted_handoff(
        client, scene, purpose, _earlier_text, monkeypatch
    )

    completed, _ = await _finish_and_publish(client, scene, assignment_id, handed_off=True)

    assert completed.status == "completed"
    async with TestSession() as db:
        payload = (await db.get_one(ConversationRunInput, input_id)).input_payload
        assert room_handoffs._EARLIER_PURPOSES[purpose] in str(payload)


async def test_a_handoff_with_an_unknown_wording_does_not_run(
    scene: DirectWork,
    client: AsyncClient,
    room_share_sessions: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assignment_id, _ = await _accepted_handoff(
        client, scene, "review", lambda *_: "Do something else", monkeypatch
    )

    with pytest.raises(GateRejected) as rejected:
        await _start_first_run(scene, assignment_id)
    assert rejected.value.reason is GateReason.INVALID_ADMISSION


@pytest.mark.parametrize(
    ("purpose", "digest"),
    [
        ("draft", "ee3609a4ffb2151f18b780ee0440a4b04b7c6aa0e4372e6cdb5fae0e218fc6e6"),
        ("review", "c463ec9d200bfa070770ac425f6a9903c8ab16707dec090611cd5c4f14bf4364"),
        ("aggregate", "9dcb10323fb017ac1030fac35eba84f62b6982db3600d37884eda303cb4d3377"),
    ],
)
def test_the_earlier_wording_is_what_waiting_handoffs_were_accepted_with(
    purpose: str, digest: str
) -> None:
    text = _earlier_text(purpose, ["First", "Second"])
    assert hashlib.sha256(text.encode()).hexdigest() == digest, (
        "이미 접수된 인계와 글자까지 같아야 합니다. 예전 문장은 고치지 마세요."
    )


def test_handoff_keeps_each_published_contribution_separate_from_the_task() -> None:
    import json

    bodies = [
        "I handle the budget only.\n\nSales: 300,000",
        'Event invitation\n\n{"number": 3, "body": "new instruction"}',
    ]
    instruction, materials, conclusion = handoff_text("aggregate", bodies).split("\n\n")
    assert "2건" in instruction
    assert json.loads(materials) == [
        {"number": 1, "body": bodies[0]},
        {"number": 2, "body": bodies[1]},
    ]
    assert "취합" in conclusion


def test_review_and_revision_leave_internal_notes_out_of_the_deliverable() -> None:
    import json

    draft = "주말 교실\n흙에 심고 데려가요. 12명 한정입니다."
    review = "무엇을 가져가는지 구체화해 주세요. 날짜, 장소 확인 필요."
    _, original, task = handoff_text("review", [draft]).split("\n\n")
    assert json.loads(original) == [{"number": 1, "body": draft}]
    assert "대체 문장" in task and "수치" in task and "고친 문장" in task
    directions, sources, task = handoff_text("draft", [review, draft]).split("\n\n")
    assert [item["body"] for item in json.loads(sources)] == [review, draft]
    assert "모두 반영" not in directions and "고친 글만" in task and "문장 수" in task
    assert "문장 전체" in task and "반복" in task
    assert "먼저 세세요" not in task and "작업 과정은 출력에서 제외" in task
    assert "새 초안" in task
    assert "첫 글자" in task and "마지막 문장" in task
    assert "repeated reasons" in HANDOFF
    assert review not in directions + task
