"""A project recommendation grants no room write or private result access."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.runtime import get_authz
from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRun
from app.models.organization import OrganizationMember, Tenant
from app.models.room import Room
from app.models.room_file import RoomFilePublication
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_read import RoomReadPosition
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_file_materials import pin_file_output
from app.services.room_generated_result import FILE_RESULT_JOB
from app.services.room_result_recovery import recover_room_result
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import OTHER_ORG_ID
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_moldy_home_rooms import ROOMS, SEARCH, STARTERS
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_metadata_commands import _input
from tests.rooms.test_room_result_publication import _finish


@pytest.mark.usefixtures("room_share_sessions")
async def test_project_same_name_private_file_and_view_revocation(
    db, raw_client, raw_test_app, monkeypatch, tmp_path
):
    monkeypatch.setattr("app.storage.object_store._STORE", LocalObjectStore(tmp_path))
    secret = "synthetic-only-room-output"
    case = await _finish(db, monkeypatch, mode="per_user", answer=secret)
    rows, reader = case.rows, case.reader
    rid = rows.room.id
    base = f"{ROOMS}/{rid}"
    rows.room.name = "Shared project"
    rows.room.purpose = "Current organization"
    other = replace(reader, org_id=OTHER_ORG_ID)
    sibling = Room(
        tenant_id=other.tenant_id,
        org_id=other.org_id,
        user_id=other.user_id,
        name=rows.room.name,
        purpose="Other organization",
    )
    db.add_all(
        [
            sibling,
            OrganizationMember(
                tenant_id=other.tenant_id, org_id=other.org_id, user_id=other.user_id
            ),
        ]
    )
    await seed_confirmed_membership(db, reader.user_id, sibling)
    await pin_file_output(
        db,
        rows.actor,
        room_id=rid,
        message_id=rows.request.message_id,
        message_version=1,
        result_file_format="markdown",
    )
    await db.commit()
    result = await recover_room_result(rows.actor, rows.run.id)
    assert result
    worker = Worker(maker=TestSession, types=(FILE_RESULT_JOB,), concurrency=1)
    assert await worker.run_once() == 1
    await worker.drain()
    await project_room_statuses(db, rows.actor, rid)
    await db.commit()

    async def access(granted):
        rights = [(f"user:{reader.user_id}", "can_view", f"room:{sibling.id}")]
        if granted:
            rights.append((f"user:{reader.user_id}", "can_view", f"room:{rid}"))
        service = direct_work_authz(rows.room, [rows.agent], extra=rights)
        await bind_request_authz(service)
        monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: service)

    await access(True)
    await _authorize_client(raw_client, rows.actor)
    candidates = base + "/files/candidates"
    params = {"assignment_id": str(rows.assignment.id)}
    owner = await raw_client.get(candidates, params=params)
    assert owner.status_code == 200
    [file] = owner.json()["items"]
    preview = f"{candidates}/{file['id']}/preview"
    assignment = f"/assignments/{rows.assignment.id}/snapshot"
    detail = await raw_client.get(base + assignment)
    assert detail.status_code == 200 and detail.json()["assignmentId"] == str(rows.assignment.id)
    visible = await raw_client.get(preview)
    assert visible.status_code == 200 and secret in visible.text
    banned = [
        secret,
        "nonpublic native graph state",
        file["id"],
        str(rows.run.id),
        str(rows.conversation.id),
        str(result),
    ]

    async def snapshot():
        async with TestSession() as read:
            positions = (
                await read.execute(
                    select(
                        RoomReadPosition.period_id,
                        RoomReadPosition.thread_id,
                        RoomReadPosition.last_read_seq,
                        RoomReadPosition.pending,
                    )
                )
            ).all()
            assignments = (
                await read.execute(
                    select(
                        RoomAssignment.id,
                        RoomAssignment.agent_id,
                        RoomAssignment.status,
                        RoomAssignment.attempt_no,
                        RoomAssignment.is_current,
                    ).order_by(RoomAssignment.id)
                )
            ).all()
            return (
                positions,
                assignments,
                [
                    await read.scalar(select(func.count()).select_from(model))
                    for model in (
                        RoomReadPosition,
                        RoomCommandReceipt,
                        RoomEvent,
                        RoomFilePublication,
                        RoomAssignment,
                        RoomMessage,
                        RoomRequest,
                        RoomTask,
                        ConversationRun,
                    )
                ],
            )

    async def search(actor):
        token = await _authorize_client(raw_client, actor)
        headers = {"X-CSRF-Token": token}
        query = {
            "trigger": "+",
            "kinds": ["room"],
            "query": "Shared project",
            "intent_hint": "view",
        }
        items = await raw_client.post(SEARCH, headers=headers, json=query)
        assert items.status_code == 200
        assert all(value not in items.text for value in banned)
        return items.json()["items"], headers

    before = await snapshot()
    match, _ = await search(other)
    assert [(r["id"], r["subtitle"]) for r in match] == [(str(sibling.id), sibling.purpose)]
    assert (await raw_client.get(base)).status_code == 404
    match, headers = await search(reader)
    assert [(r["id"], r["subtitle"], r["url"]) for r in match] == [
        (str(rid), rows.room.purpose, f"/projects/{rid}")
    ]
    assert (await raw_client.get(STARTERS)).json()["projects"]
    for path in (
        base,
        base + "/snapshot",
        base + "/history",
        base + "/files",
        base + "/work-items?group=waiting",
    ):
        view = await raw_client.get(path)
        assert view.status_code == 200, (path, view.status_code)
        assert all(value not in view.text for value in banned)
        if path == base:
            assert view.json()["permissions"] == ["can_view"]
    for path in (
        base + assignment,
        preview,
        candidates + f"?assignment_id={rows.assignment.id}",
        f"/api/conversations/{rows.conversation.id}/messages",
        f"/api/conversations/{rows.conversation.id}/runs/{rows.run.id}",
        f"/api/conversations/{rows.conversation.id}/ag-ui/snapshot",
    ):
        hidden = await raw_client.get(path)
        assert hidden.status_code == 404 and all(value not in hidden.text for value in banned)
    commands: tuple[dict[str, object], ...] = (
        {"operation": "room_post", "text": "must never be posted"},
        {
            "operation": "room_assign",
            "taskId": str(rows.task.id),
            "expectedAssignmentId": str(rows.assignment.id),
            "agentId": str(rows.agent.id),
        },
    )
    for command in commands:
        command["clientRequestId"] = str(uuid4())
        rejected = await raw_client.post(
            base + "/commands", headers=headers, json=_input(str(rid), command)
        )
        assert rejected.status_code in (403, 404), rejected.status_code
    assert await snapshot() == before
    await access(False)
    assert not (await search(reader))[0]
    assert not (await raw_client.get(STARTERS)).json()["projects"]
    for suffix in ("", "/files", "/history", "/snapshot", assignment):
        denied = await raw_client.get(base + suffix)
        assert denied.status_code == 404 and all(value not in denied.text for value in banned)
    await access(True)
    assert len((await search(reader))[0]) == 1
    tenant = await db.get_one(Tenant, reader.tenant_id)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    retained, headers = await search(reader)
    assert [(r["id"], r["allowed_intents"]) for r in retained] == [(str(rid), ["view"])]
    assert not (await raw_client.get(STARTERS)).json()["projects"]
    assert (await raw_client.get(base)).json()["permissions"] == ["can_view"]
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    stopped = await raw_client.post(
        SEARCH,
        headers=headers,
        json={"trigger": "+", "query": "Shared project", "kinds": ["room"], "intent_hint": "view"},
    )
    assert stopped.status_code == 404 and str(rid) not in stopped.text
    assert (await raw_client.get(base)).status_code == 404
    assert await snapshot() == before
