"""Public file attribution is resolved for the current viewer and Room."""

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.jobs.worker import Worker
from app.models.room import Room, RoomAgent, RoomFileVersion, RoomMemberPeriod
from app.models.room_file import RoomFilePublication
from app.schemas.room_files import RoomPublishedFileView
from app.services import room_file_attribution, room_file_publications
from app.services.room_file_attribution import FilePair, published_file_views
from app.services.room_file_materials import pin_file_output
from app.services.room_file_publications import register_file, visible_file
from app.services.room_generated_result import FILE_RESULT_JOB
from app.services.room_result_recovery import recover_room_result
from app.storage.object_store import LocalObjectStore
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_result_publication import _envelope, _finish, _publish


@pytest.mark.usefixtures("room_share_sessions")
async def test_withdrawal_after_attribution_excludes_only_the_revoked_file(
    db: AsyncSession,
    tmp_path: Path,
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr("app.storage.object_store._STORE", LocalObjectStore(tmp_path))
    work = await make_direct_work(db, agent_count=0)
    room_id = work.room.id
    actor = work.actor
    service = direct_work_authz(
        work.room,
        [],
        extra=[
            (f"user:{actor.user_id}", verb, f"room:{room_id}")
            for verb in ("can_edit_room", "can_revoke")
        ],
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: service)
    ids: list[UUID] = []
    for name in ("withdraw.txt", "keep.txt"):
        file, _ = await register_file(
            db,
            actor,
            room_id=room_id,
            command_id=uuid4(),
            filename=name,
            media_type="text/plain",
            content=name.encode(),
            authz=service,
        )
        ids.append(file.id)
    withdrawn, available = ids
    captured: list[UUID] = []

    async def revoke_after_projection(
        session: AsyncSession,
        viewer: OrgContext,
        *,
        room_id: UUID,
        pairs: Sequence[FilePair],
        authz: AuthzService | None = None,
    ) -> list[RoomPublishedFileView]:
        views = await published_file_views(
            session, viewer, room_id=room_id, pairs=pairs, authz=authz
        )
        captured.extend(view.id for view in views)
        assert set(captured) == {withdrawn, available}
        async with TestSession() as mutation:
            await room_file_publications.revoke_file(
                mutation,
                actor,
                room_id=room_id,
                command_id=uuid4(),
                version_id=withdrawn,
                authz=service,
            )
        return views

    await _authorize_client(raw_client, actor)
    base = f"/api/rooms/{room_id}/files"
    with monkeypatch.context() as patch:
        patch.setattr(room_file_attribution, "published_file_views", revoke_after_projection)
        response = await raw_client.get(base)
    assert set(captured) == {withdrawn, available} and response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["items"]] == [str(available)]
    assert (await raw_client.get(f"{base}/{withdrawn}/download")).status_code == 404
    assert (await raw_client.get(f"{base}/{available}/download")).content == b"keep.txt"


async def _list_during_change(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    base: str,
    expected_files: set[UUID],
    change: Callable[[], Awaitable[None]],
) -> dict:
    original = room_file_publications.visible_file_ids
    changed = False

    async def interleave(
        db: AsyncSession,
        actor: OrgContext,
        *,
        room_id: UUID,
        version_ids: set[UUID],
        authz: AuthzService | None = None,
    ) -> set[UUID]:
        nonlocal changed
        if version_ids == expected_files and not changed:
            changed = True
            await change()
        return await original(db, actor, room_id=room_id, version_ids=version_ids, authz=authz)

    with monkeypatch.context() as patch:
        patch.setattr(room_file_publications, "visible_file_ids", interleave)
        response = await client.get(base)
    assert changed and response.status_code == 200, response.text
    items = {item["id"]: item for item in response.json()["items"]}
    assert set(items) == {str(version) for version in expected_files}
    return items


@pytest.mark.usefixtures("room_share_sessions")
@pytest.mark.parametrize("withdraw", ["agent", "source_message"])
async def test_file_views_separate_authority_to_read_and_follow_a_result(
    db: AsyncSession,
    tmp_path: Path,
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    withdraw: str,
) -> None:
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr("app.storage.object_store._STORE", store)
    answer = "Separate approved copy.\n"
    case = await _finish(db, monkeypatch, mode="per_user", answer=answer)
    rows, reader = case.rows, case.reader
    room_id = rows.room.id
    base = f"/api/rooms/{room_id}/files"
    sibling = Room(tenant_id=reader.tenant_id, org_id=reader.org_id, user_id=reader.user_id)
    db.add(sibling)
    await seed_confirmed_membership(db, reader.user_id, sibling)
    cross = f"/api/rooms/{sibling.id}/files"
    authz = direct_work_authz(
        rows.room,
        [rows.agent],
        extra=[
            (f"user:{reader.user_id}", verb, f"room:{room_id}")
            for verb in ("can_view", "can_moderate")
        ]
        + [
            (f"user:{rows.actor.user_id}", "can_edit_room", f"room:{room_id}"),
            (f"user:{rows.actor.user_id}", "can_revoke", f"room:{room_id}"),
            (f"user:{reader.user_id}", "can_view", f"room:{sibling.id}"),
        ],
    )
    await bind_request_authz(authz)
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    ref, _ = await register_file(
        db,
        rows.actor,
        room_id=room_id,
        command_id=uuid4(),
        filename="approved.txt",
        media_type="text/plain",
        content=b"reference",
        authz=authz,
    )
    await pin_file_output(
        db,
        rows.actor,
        room_id=room_id,
        message_id=rows.request.message_id,
        message_version=1,
        result_file_format="markdown",
    )
    await db.commit()
    result_id = await recover_room_result(rows.actor, rows.run.id)
    assert result_id is not None
    worker = Worker(maker=TestSession, types=(FILE_RESULT_JOB,), concurrency=1)
    assert await worker.run_once() == 1
    await worker.drain()

    csrf = await _authorize_client(raw_client, rows.actor)
    params = {"assignment_id": str(rows.assignment.id)}
    private = await raw_client.get(f"{base}/candidates", params=params)
    assert private.status_code == 200, private.text
    [candidate] = private.json()["items"]
    preview = await raw_client.get(f"{base}/candidates/{candidate['id']}/preview")
    assert preview.status_code == 200
    assert preview.headers.get_list("cache-control") == ["private, no-store"]
    assert not (
        {"source_kind", "author", "related_assignment_id", "assignment_id", "run_id"}
        & candidate.keys()
    )
    public = await raw_client.get(base)
    assert public.status_code == 200 and [item["id"] for item in public.json()["items"]] == [
        str(ref.id)
    ]
    response = await raw_client.post(
        f"{base}/candidates/{candidate['id']}/publish",
        json={"client_request_id": str(uuid4()), "sha256": candidate["sha256"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.text
    shared = response.json()
    shared_id = shared["id"]

    for actor in (rows.actor, reader):
        await _authorize_client(raw_client, actor)
        response = await raw_client.get(base)
        assert response.status_code == 200
        items = {entry["id"]: entry for entry in response.json()["items"]}
        assert set(items) == {str(ref.id), shared_id}
        reference, published = items[str(ref.id)], items[shared_id]
        assert published["can_revoke"] == reference["can_revoke"] == (actor == rows.actor)
        if actor == rows.actor:
            assert shared == published
            assert ref.model_dump(mode="json", by_alias=True) == reference
        assert (
            reference["source_kind"] == "reference"
            and reference.get("related_assignment_id") is None
        )
        assert (reference["author"]["kind"], reference["author"]["id"]) == (
            "user",
            str(rows.actor.user_id),
        )
        assert reference["author"]["isSelf"] == (actor == rows.actor)
        assert published["source_kind"] == "shared_result"
        assert (published["author"]["kind"], published["author"]["id"]) == (
            "agent",
            str(rows.agent.id),
        )
        expected_assignment = str(rows.assignment.id) if actor == rows.actor else None
        assert published.get("related_assignment_id") == expected_assignment
        single = await visible_file(
            db, actor, room_id=room_id, version_id=UUID(shared_id), authz=authz
        )
        assert single is not None and single.model_dump(mode="json", by_alias=True) == published
        assert all(
            str(value) not in response.text
            for value in (candidate["id"], rows.run.id, rows.conversation.id, result_id)
        )
    assert (await raw_client.get(f"{base}/candidates", params=params)).status_code == 404
    assert (await raw_client.get(f"{base}/candidates/{candidate['id']}/preview")).status_code == 404
    other = await raw_client.get(cross)
    assert other.status_code == 200 and other.json()["items"] == []
    assert (
        await visible_file(db, reader, room_id=sibling.id, version_id=UUID(shared_id), authz=authz)
        is None
    )
    for suffix in (
        f"/{shared_id}/download",
        f"/{ref.id}/preview",
        f"/candidates/{candidate['id']}/preview",
    ):
        assert (await raw_client.get(cross + suffix)).status_code == 404

    if withdraw == "agent":

        async def remove_task_access() -> None:
            async with TestSession() as mutation:
                agent = await mutation.get_one(RoomAgent, rows.roster.id)
                agent.agent_id = None
                await mutation.commit()

        await _authorize_client(raw_client, rows.actor)
        in_flight = await _list_during_change(
            raw_client,
            monkeypatch,
            base=base,
            expected_files={ref.id, UUID(shared_id)},
            change=remove_task_access,
        )
        assert in_flight[shared_id]["related_assignment_id"] is None
        assert not (in_flight[shared_id]["author"] or {}).get("id")
    else:
        await _publish(
            reader,
            authz,
            room_id,
            _envelope(
                room_id,
                {
                    "operation": "room_hide",
                    "clientRequestId": str(uuid4()),
                    "messageId": str(rows.request.message_id),
                    "expectedVersion": 1,
                    "reason": "personal_data",
                },
            ),
        )
    for actor in (rows.actor, reader):
        await _authorize_client(raw_client, actor)
        response = await raw_client.get(base)
        assert response.status_code == 200, response.text
        [published] = [entry for entry in response.json()["items"] if entry["id"] == shared_id]
        assert (
            published["source_kind"] == "shared_result"
            and published.get("related_assignment_id") is None
        )
        if withdraw == "agent" or (author := published.get("author")) is None:
            assert not (published.get("author") or {}).get("id")
            assert rows.agent.name not in str(published.get("author"))
        else:
            assert author.get("id") in (None, str(rows.agent.id))
        download = await raw_client.get(f"{base}/{shared_id}/download")
        assert download.status_code == 200 and download.content == answer.encode()
        assert download.headers["cache-control"] == "private, no-store"

    async def rejoin_uploader() -> None:
        async with TestSession() as mutation:
            previous = await mutation.get_one(RoomMemberPeriod, rows.period.id)
            previous.ended_at = datetime.now(UTC)
            await mutation.flush()
            room = await mutation.get_one(Room, room_id)
            [current] = await seed_confirmed_membership(mutation, rows.actor.user_id, room)
            assert current.id != previous.id
            await mutation.commit()

    await _authorize_client(raw_client, reader)
    in_flight = await _list_during_change(
        raw_client,
        monkeypatch,
        base=base,
        expected_files={ref.id, UUID(shared_id)},
        change=rejoin_uploader,
    )
    reference = in_flight[str(ref.id)]
    assert not (reference.get("author") or {}).get("id")
    assert reference.get("related_assignment_id") is None
    assert (await raw_client.get(f"{base}/{ref.id}/download")).content == b"reference"

    versions = (
        (
            await db.execute(
                select(RoomFileVersion, RoomFilePublication)
                .join(RoomFilePublication, RoomFilePublication.id == RoomFileVersion.id)
                .where(RoomFileVersion.room_id == room_id)
            )
        )
        .tuples()
        .all()
    )
    assert len(versions) == 2
    assert (
        await published_file_views(db, reader, room_id=sibling.id, pairs=versions, authz=authz)
        == []
    )
