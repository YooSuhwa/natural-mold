"""Renaming an approved Room file publishes a checked copy of the exact selected version."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.config import settings
from app.conversation_gate.korean_detector import MODEL_ID
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.room_file import RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.room_files import RoomFileView
from app.services import room_file_objects
from app.storage.object_store import DEFAULT_CHUNK, LocalObjectStore
from tests.authz.d04_support import allow
from tests.rooms.direct_work_fixture import DirectWork, direct_work_authz, make_direct_work
from tests.rooms.test_room_file_publications import _authorize_client
from tests.rooms.test_room_metadata_reads import _policy
from tests.test_conversation_gate_korean_detector import InstallWire, wire

__all__ = ["wire"]

BODY = "회의록\n확정한 문구\n".encode()


@dataclass
class Files:
    client: AsyncClient
    work: DirectWork
    csrf: str
    store: LocalObjectStore

    @property
    def base(self) -> str:
        return f"/api/rooms/{self.work.room.id}/files"

    async def upload(self, source: RoomFileView | None = None) -> Response:
        headers = {
            "X-Client-Request-Id": str(uuid4()),
            "X-CSRF-Token": self.csrf,
            "Content-Type": "text/plain",
            "X-Room-Filename": "original.txt",
        }
        if source:
            headers["X-Room-File-Id"] = str(source.file_id)
            headers["X-Expected-Version"] = str(source.version)
        return await self.client.post(self.base, content=BODY, headers=headers)

    async def rename(self, source: RoomFileView, name: str, key: UUID | None = None) -> Response:
        return await self.client.post(
            f"{self.base}/{source.id}/rename",
            headers={"X-CSRF-Token": self.csrf},
            json={
                "client_request_id": str(key or uuid4()),
                "expected_version": source.version,
                "name": name,
            },
        )

    async def revoke(self, version: RoomFileView) -> None:
        response = await self.client.delete(
            f"{self.base}/{version.id}",
            headers={"X-CSRF-Token": self.csrf, "X-Client-Request-Id": str(uuid4())},
        )
        assert response.status_code == 204, response.text


@pytest.fixture
async def files(
    raw_test_app: FastAPI,
    raw_client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Files:
    work = await make_direct_work(db, agent_count=0)
    ref = f"room:{work.room.id}"
    authz = direct_work_authz(
        work.room,
        [],
        extra=allow(("can_edit_room", ref), ("can_revoke", ref), ("can_archive", ref)),
    )
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)
    store = LocalObjectStore(tmp_path / "objects")
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: store)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    csrf = _authorize_client(raw_client, work.actor)
    return Files(raw_client, work, csrf, store)


def _created(response: Response) -> RoomFileView:
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return RoomFileView.model_validate(response.json())


async def test_rename_preserves_source_redacts_new_name_and_replays_only_for_current_editor(
    files: Files,
    db: AsyncSession,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _policy(db, tenant_id=files.work.actor.tenant_id)
    first = _created(await files.upload())
    secret, key = "synthetic.reviewer@example.com", uuid4()
    proposed = f"Reviewed by {secret} today.txt"
    unsigned = await files.client.post(
        f"{files.base}/{first.id}/rename",
        json={"client_request_id": str(key), "expected_version": first.version, "name": proposed},
    )
    assert unsigned.status_code == 403 and secret not in unsigned.text
    second = _created(await files.rename(first, proposed, key))
    assert second.file_id == first.file_id and second.id != first.id and second.version == 2
    assert second.name == "Reviewed by [이메일] today.txt"
    assert second.byte_size == first.byte_size == len(BODY)
    assert second.sha256 == first.sha256 == sha256(BODY).hexdigest()
    assert second.media_type == first.media_type == "text/plain"
    for version in (first, second):
        content = await files.client.get(f"{files.base}/{version.id}/download")
        assert content.status_code == 200 and content.content == BODY
    listed = await files.client.get(files.base)
    assert listed.status_code == 200 and secret not in listed.text
    assert {row["name"] for row in listed.json()["items"]} == {"original.txt", second.name}

    _created(await files.rename(second, "final.txt"))
    retry = await files.rename(first, proposed, key)
    assert retry.status_code == 200 and retry.json()["id"] == str(second.id)
    assert (await files.rename(first, "different.txt", key)).status_code == 409
    assert (await files.rename(first, proposed)).status_code == 409
    receipt = (
        await db.scalars(select(RoomCommandReceipt).where(RoomCommandReceipt.command_id == key))
    ).one()
    assert receipt.operation == "room_rename_file"
    assert receipt.result is not None and receipt.result["fileVersionId"] == str(second.id)
    assert receipt.result["attributionFileVersionId"] == str(first.id)
    audit = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == "room.file_rename"))
    ).all()
    events = (await db.scalars(select(RoomEvent).where(RoomEvent.origin_id == second.id))).all()
    assert len(audit) == 2 and len(events) == 1
    assert events[0].kind == "file.published" and events[0].object_version == 2
    assert secret not in str(receipt.result)
    assert all(secret not in str(row.event_metadata) for row in audit)
    assert events[0].status is None and events[0].wait_reason is None

    # Even a successful receipt requires fresh edit permission on replay.
    viewer = direct_work_authz(files.work.room, [])
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: viewer)
    assert (await files.client.get(f"{files.base}/{second.id}/preview")).status_code == 200
    forbidden = await files.rename(first, proposed, key)
    assert forbidden.status_code == 403, forbidden.text
    assert second.name not in forbidden.text and secret not in forbidden.text


async def test_rename_rejects_wrong_type_invalid_name_and_blocked_pii_without_a_copy(
    files: Files,
    db: AsyncSession,
) -> None:
    await _policy(db, action="block", tenant_id=files.work.actor.tenant_id)
    first = _created(await files.upload())
    for name in (
        "report.md",
        "report.png",
        "nested/report.txt",
        ".hidden.txt",
        "private@example.com.txt",
    ):
        response = await files.rename(first, name)
        assert response.status_code == 422, response.text
        assert name not in response.text
    assert await db.scalar(select(func.count()).select_from(RoomFileObject)) == 1
    assert await db.scalar(select(func.count()).select_from(RoomFilePublication)) == 1
    assert await db.scalar(select(func.count()).select_from(RoomCommandReceipt)) == 1
    assert len(await files.store.list_prefix(f"tenants/{files.work.actor.tenant_id}/")) == 1


async def test_required_detector_outage_does_not_consume_a_rename(
    files: Files,
    db: AsyncSession,
    wire: InstallWire,
) -> None:
    tenant = await db.get_one(Tenant, files.work.actor.tenant_id)
    tenant.settings = {
        **(tenant.settings or {}),
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", prohibit_original=True, required_detector="kr_model"
        ).model_dump(mode="json"),
    }
    await db.commit()
    failed = True
    name, key = "reviewed.txt", uuid4()

    def detector(request: Request) -> Response:
        if failed and json.loads(request.content)["texts"] == [name]:
            return Response(503)
        return Response(200, json={"model": MODEL_ID, "results": [[]]})

    seen = wire(detector)
    first = _created(await files.upload())
    unavailable = await files.rename(first, name, key)
    assert unavailable.status_code == 503, unavailable.text
    assert unavailable.json()["error"]["code"] == "CONVERSATION_GATE_DETECTOR_UNAVAILABLE"
    assert any(req.method == "POST" and json.loads(req.content)["texts"] == [name] for req in seen)
    assert await db.scalar(select(func.count()).select_from(RoomFileObject)) == 1
    assert (
        await db.scalar(select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == key))
        is None
    )
    failed = False
    assert _created(await files.rename(first, name, key)).version == 2


@pytest.mark.parametrize("write", ["rename", "upload"])
async def test_next_version_after_withdrawal_uses_latest_visible_source_but_never_reuses_version(
    files: Files,
    write: str,
) -> None:
    first = _created(await files.upload())
    second = _created(await files.rename(first, "second.txt"))

    async def change() -> Response:
        return (
            await files.rename(first, "third.txt")
            if write == "rename"
            else await files.upload(first)
        )

    assert (await change()).status_code == 409
    await files.revoke(second)
    third = _created(await change())
    assert third.file_id == first.file_id and third.version == 3
    assert third.sha256 == first.sha256
    visible = (await files.client.get(files.base)).json()["items"]
    assert {v["id"] for v in visible} == {str(first.id), str(third.id)}


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("during_copy", ["revoke", "archive", "update", "duplicate"])
async def test_rename_rechecks_source_and_receipt_after_staging(
    files: Files,
    during_copy: str,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _created(await files.upload())
    [original] = await files.store.list_prefix(f"tenants/{files.work.actor.tenant_id}/")
    rename_key = uuid4()
    proposed = "approved.txt"
    real_chunks = files.store.iter_chunks
    copied_keys: list[str] = []

    async def intervene(key: str, chunk_size: int = DEFAULT_CHUNK) -> AsyncIterator[bytes]:
        async for chunk in real_chunks(key, chunk_size):
            yield chunk
        if key == original.key or copied_keys:
            return
        # The new checked object is durable, but its version has not been committed yet.
        copied_keys.append(key)
        if during_copy == "revoke":
            await files.revoke(first)
        elif during_copy == "archive":
            archived = await files.client.post(
                f"/api/rooms/{files.work.room.id}/archive", headers={"X-CSRF-Token": files.csrf}
            )
            assert archived.status_code == 200, archived.text
        elif during_copy == "update":
            _created(await files.upload(first))
        else:
            _created(await files.rename(first, proposed, rename_key))

    monkeypatch.setattr(files.store, "iter_chunks", intervene)
    response = await files.rename(first, proposed, rename_key)
    assert len(copied_keys) == 1
    visible = (await files.client.get(files.base)).json()["items"]
    assert not await files.store.exists(copied_keys[0])
    if during_copy == "duplicate":
        assert response.status_code == 200, response.text
        assert [v["id"] for v in visible if v["version"] == 2] == [response.json()["id"]]
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomCommandReceipt)
                .where(RoomCommandReceipt.command_id == rename_key)
            )
            == 1
        )
    else:
        assert response.status_code == (409 if during_copy == "update" else 404), response.text
        assert all(v["name"] != proposed for v in visible)
        assert (
            await db.scalar(
                select(RoomCommandReceipt.id).where(RoomCommandReceipt.command_id == rename_key)
            )
            is None
        )
    publications = 1 if during_copy in ("revoke", "archive") else 2
    assert await db.scalar(select(func.count()).select_from(RoomFilePublication)) == publications
    assert await db.scalar(select(func.count()).select_from(RoomFileObject)) == publications
    assert (
        await db.scalar(
            select(func.count()).select_from(RoomEvent).where(RoomEvent.kind == "file.published")
        )
        == publications
    )
