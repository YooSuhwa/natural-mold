"""File versions travel as authenticated, non-cacheable UTF-8 bytes."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import create_access_token, create_csrf_token
from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.models.authz import ResourceGrant
from app.models.room import Room, RoomFileVersion, RoomMemberPeriod
from app.models.room_file import RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.services import room_file_objects
from app.services.room_membership import confirm_room_members, reconcile_room_members
from app.storage.object_store import DEFAULT_CHUNK, LocalObjectStore
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership


def _authorize_client(client: AsyncClient, actor: OrgContext) -> str:
    csrf = create_csrf_token(actor.user_id)
    client.cookies.set(settings.cookie_name_csrf, csrf)
    client.cookies.set(settings.cookie_name_access, create_access_token(actor.user_id))
    client.cookies.set(ACTIVE_ORG_COOKIE, str(actor.org_id))
    return csrf


async def test_browser_upload_preview_download_and_revoke(
    db: AsyncSession,
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    room_ref = f"room:{work.room.id}"
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit_room", room_ref), ("can_revoke", room_ref))
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    csrf = _authorize_client(raw_client, work.actor)
    base = f"/api/rooms/{work.room.id}/files"
    origin = settings.cors_origins_list[0]
    headers = {
        "Content-Type": "text/markdown; charset=utf-8",
        "X-Room-Filename": quote("회의록.md"),
        "X-Client-Request-Id": str(uuid4()),
        "X-CSRF-Token": csrf,
    }
    requested = {*headers, "X-Room-File-Id", "X-Expected-Version"}
    for method in ("POST", "DELETE"):
        preflight = await raw_client.options(
            base if method == "POST" else f"{base}/{uuid4()}",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": ", ".join(sorted(requested)),
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == origin
        assert preflight.headers["access-control-allow-credentials"] == "true"
        permitted = preflight.headers["access-control-allow-headers"].lower().split(", ")
        assert {name.lower() for name in requested} <= set(permitted)

    body = "# 회의록\n검토한 항목\n".encode()
    headers["Origin"] = origin
    uploaded = await raw_client.post(base, content=body, headers=headers)
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.headers["access-control-allow-origin"] == origin
    item = uploaded.json()
    assert item["name"] == "회의록.md" and item["media_type"] == "text/markdown"
    replayed = await raw_client.post(base, content=body, headers=headers)
    assert replayed.status_code == 200 and replayed.json() == item
    for route, mode in (("preview", "inline"), ("download", "attachment")):
        read = await raw_client.get(f"{base}/{item['id']}/{route}", headers={"Origin": origin})
        assert read.status_code == 200 and read.content == body
        assert read.headers["content-type"] == "text/markdown; charset=utf-8"
        assert (
            read.headers["content-disposition"] == f"{mode}; filename*=UTF-8''{quote('회의록.md')}"
        )
        assert read.headers["cache-control"] == "private, no-store"
        assert read.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in read.headers["content-security-policy"]

    replaced = await raw_client.post(
        base,
        headers={
            **headers,
            "X-Room-File-Id": item["file_id"],
            "X-Expected-Version": str(item["version"]),
            "X-Client-Request-Id": str(uuid4()),
        },
        content=b"updated",
    )
    assert replaced.status_code == 201 and replaced.json()["version"] == item["version"] + 1
    revoked = await raw_client.delete(
        f"{base}/{item['id']}", headers={**headers, "X-Client-Request-Id": str(uuid4())}
    )
    assert revoked.status_code == 204 and not revoked.content
    unavailable = await raw_client.get(f"{base}/{item['id']}/download")
    assert (
        unavailable.status_code == 404
        and unavailable.headers["cache-control"] == "private, no-store"
    )
    assert [entry["id"] for entry in (await raw_client.get(base)).json()["items"]] == [
        replaced.json()["id"]
    ]


def _editor_grant(room: Room, user_id: UUID) -> ResourceGrant:
    return ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        relation="editor",
        principal_type="user",
        principal_id=user_id,
    )


@pytest.mark.parametrize("operation", ["receive", "register", "preview"])
async def test_rejoin_during_file_io_requires_a_new_request(
    operation: str,
    db: AsyncSession,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    editor = unit_context(OTHER_USER_ID)
    room_id = work.room.id
    grant = _editor_grant(work.room, editor.user_id)
    db.add(grant)
    [period] = await seed_confirmed_membership(db, editor.user_id, work.room)
    grant_id, original_period_id = grant.id, period.id
    await db.commit()
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=[
            (f"user:{editor.user_id}", verb, f"room:{room_id}")
            for verb in ("can_view", "can_edit_room")
        ],
    )
    store = LocalObjectStore(tmp_path)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    data = b"material for current recipients"

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    csrf = _authorize_client(raw_client, editor)
    base = f"/api/rooms/{room_id}/files"

    async def register(content: bytes | AsyncIterator[bytes] = data) -> Response:
        return await raw_client.post(
            base,
            headers={
                "Content-Type": "text/plain",
                "X-Room-Filename": "notes.txt",
                "X-Client-Request-Id": str(uuid4()),
                "X-CSRF-Token": csrf,
            },
            content=content,
        )

    rejoined: list[UUID] = []

    async def rejoin() -> None:
        # Revoke the editor's last source, then confirm a new one in a separate
        # membership transaction while the upload or object read is in flight.
        async with TestSession() as other:
            room = await other.get_one(Room, room_id)
            old_grant = await other.get_one(ResourceGrant, grant_id)
            old_grant.state = "revoked"
            await other.flush()
            await reconcile_room_members(other, room, authz=authz)
            await other.commit()
            old_period = await other.get_one(RoomMemberPeriod, original_period_id)
            assert old_period.ended_at is not None
            other.add(_editor_grant(room, editor.user_id))
            await other.flush()
            assert await confirm_room_members(other, room, authz)
            await other.commit()
            new_period_id = await other.scalar(
                select(RoomMemberPeriod.id).where(
                    RoomMemberPeriod.room_id == room_id,
                    RoomMemberPeriod.user_id == editor.user_id,
                    RoomMemberPeriod.ended_at.is_(None),
                )
            )
            assert new_period_id is not None and new_period_id != original_period_id
            rejoined.append(new_period_id)

    async def incoming_chunks() -> AsyncIterator[bytes]:
        yield data[:4]
        await rejoin()
        yield data[4:]

    original_iter_chunks = store.iter_chunks

    async def rejoin_after_copy(key: str, chunk_size: int = DEFAULT_CHUNK) -> AsyncIterator[bytes]:
        async for chunk in original_iter_chunks(key, chunk_size):
            yield chunk
        if not rejoined:
            await rejoin()

    version_id = None
    if operation == "preview":
        created = await register()
        assert created.status_code == 201, created.text
        version_id = created.json()["id"]
    if operation == "receive":
        denied = await register(incoming_chunks())
    else:
        monkeypatch.setattr(store, "iter_chunks", rejoin_after_copy)
        denied = (
            await raw_client.get(f"{base}/{version_id}/preview") if version_id else await register()
        )
    assert denied.status_code == 404, denied.text
    assert denied.json()["error"]["code"] == "ROOM_NOT_FOUND" and len(rejoined) == 1
    if version_id is None:
        assert (await raw_client.get(base)).json()["items"] == []
        for model in (RoomFileVersion, RoomFilePublication, RoomFileObject, RoomCommandReceipt):
            assert await db.scalar(select(model.id).where(model.room_id == room_id)) is None
        assert (
            await db.scalar(
                select(RoomEvent.id).where(
                    RoomEvent.room_id == room_id, RoomEvent.kind == "file.published"
                )
            )
            is None
        )
        assert await store.list_prefix(f"tenants/{editor.tenant_id}/") == []
        created = await register()
        assert created.status_code == 201, created.text
        version_id = created.json()["id"]
        receipt = await db.scalars(
            select(RoomCommandReceipt).where(RoomCommandReceipt.room_id == room_id)
        )
        assert receipt.one().member_period_id == rejoined[0]
    current = await raw_client.get(f"{base}/{version_id}/download")
    assert current.status_code == 200 and current.content == data


async def test_cancel_during_object_put_leaves_a_recoverable_private_lease(
    db: AsyncSession,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit_room", f"room:{work.room.id}"))
    )
    store = LocalObjectStore(tmp_path)
    entered, proceed, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real_put = store.put_bytes

    async def delayed_put(key: str, data: bytes, *, content_type: str | None = None) -> None:
        entered.set()
        await proceed.wait()
        await real_put(key, data, content_type=content_type)
        finished.set()

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    monkeypatch.setattr(store, "put_bytes", delayed_put)
    csrf = _authorize_client(raw_client, work.actor)
    route = f"/api/rooms/{work.room.id}/files"
    request = asyncio.create_task(
        raw_client.post(
            route,
            headers={
                "Content-Type": "text/plain",
                "X-Room-Filename": "notes.txt",
                "X-Client-Request-Id": str(uuid4()),
                "X-CSRF-Token": csrf,
            },
            content=b"Reviewed before the object writer started.",
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        request.cancel()
        await asyncio.sleep(0)
        request.cancel()
        await asyncio.sleep(0)
        assert not request.done()
    finally:
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert finished.is_set()
    assert (await raw_client.get(route)).json()["items"] == []
    stored = await store.list_prefix(f"tenants/{work.actor.tenant_id}/")
    assert len(stored) == 1
    await db.execute(
        update(RoomFileObject)
        .where(RoomFileObject.room_id == work.room.id)
        .values(cleanup_after=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db.commit()
    assert await room_file_objects.sweep_unlinked_files(db, tenant_id=work.actor.tenant_id) == 1
    assert not await store.exists(stored[0].key)


async def test_storage_outage_keeps_the_lease_and_original_error(
    db: AsyncSession,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    authz = direct_work_authz(
        work.room, work.agents, extra=allow(("can_edit_room", f"room:{work.room.id}"))
    )
    store = LocalObjectStore(tmp_path)
    readback = store.iter_chunks
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    csrf = _authorize_client(raw_client, work.actor)
    route = f"/api/rooms/{work.room.id}/files"
    headers = {
        "Content-Type": "text/plain",
        "X-Room-Filename": "notes.txt",
        "X-Client-Request-Id": str(uuid4()),
        "X-CSRF-Token": csrf,
    }

    async def read_then_fail(key: str, chunk_size: int) -> AsyncIterator[bytes]:
        async for chunk in readback(key, chunk_size):
            yield chunk
        raise OSError("store unavailable after write")

    async def unavailable(key: str) -> None:
        raise OSError("store unavailable during cleanup")

    with monkeypatch.context() as outage:
        outage.setattr(store, "iter_chunks", read_then_fail)
        outage.setattr(store, "delete", unavailable)
        failed = await raw_client.post(route, content=b"approved content", headers=headers)
        assert failed.status_code == 503, failed.text
        assert failed.json()["error"]["code"] == "ROOM_FILE_STORAGE_UNAVAILABLE"
    assert (await raw_client.get(route)).json()["items"] == []
    lease = (
        await db.scalars(select(RoomFileObject).where(RoomFileObject.room_id == work.room.id))
    ).one()
    assert await store.exists(room_file_objects.object_key(lease))
    lease.cleanup_after = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    assert await room_file_objects.sweep_unlinked_files(db, tenant_id=work.actor.tenant_id) == 1
    retried = await raw_client.post(route, content=b"approved content", headers=headers)
    assert retried.status_code == 201


async def test_file_revocation_for_shared_editors_and_personal_room_owners(
    db: AsyncSession,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    editor = unit_context(OTHER_USER_ID)
    db.add(_editor_grant(work.room, editor.user_id))
    await seed_confirmed_membership(db, editor.user_id, work.room)
    await db.commit()
    room_ref = f"room:{work.room.id}"
    shared_authz = direct_work_authz(
        work.room,
        work.agents,
        extra=allow(("can_edit_room", room_ref), ("can_revoke", room_ref))
        | {(f"user:{editor.user_id}", verb, room_ref) for verb in ("can_view", "can_edit_room")},
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: shared_authz)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    route = f"/api/rooms/{work.room.id}/files"

    async def upload(actor: OrgContext) -> UUID:
        csrf = _authorize_client(raw_client, actor)
        response = await raw_client.post(
            route,
            headers={
                "Content-Type": "text/plain",
                "X-Room-Filename": "notes.txt",
                "X-Client-Request-Id": str(uuid4()),
                "X-CSRF-Token": csrf,
            },
            content=b"Room notes",
        )
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    async def revoke(actor: OrgContext, version: UUID, command: UUID | None = None) -> int:
        csrf = _authorize_client(raw_client, actor)
        return (
            await raw_client.delete(
                f"{route}/{version}",
                headers={
                    "X-Client-Request-Id": str(command or uuid4()),
                    "X-CSRF-Token": csrf,
                },
            )
        ).status_code

    owned, edited = await upload(work.actor), await upload(editor)
    assert await revoke(editor, edited) == 403
    assert await revoke(editor, owned) == 403
    assert (await raw_client.get(f"{route}/{edited}/download")).status_code == 200

    personal = AuthzService(FakeAuthz(), mode="legacy")
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: personal)
    assert await revoke(editor, owned) == 404
    assert await revoke(work.actor, edited) == 404
    command = uuid4()
    assert await revoke(work.actor, owned, command) == 204
    assert await revoke(work.actor, owned, command) == 204
    assert (await raw_client.get(f"{route}/{owned}/download")).status_code == 404
    assert (await raw_client.get(f"{route}/{edited}/download")).status_code == 200

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: shared_authz)
    assert await revoke(work.actor, edited) == 204
