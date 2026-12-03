"""Inspect the two supported file types through the actual Room HTTP and local object store."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote
from uuid import uuid4

from app.config import settings
from app.models.organization import TenantRoleGrant
from app.models.room import RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage
from room_http import checked
from sqlalchemy import func, select

if TYPE_CHECKING:
    import httpx
    from work_fixtures import WorkFixture


def base(fixture: WorkFixture) -> str:
    return f"/api/rooms/{fixture.room_id}/files"


def no_store(response: httpx.Response) -> None:
    assert "no-store" in {
        part.strip().lower() for part in response.headers.get("cache-control", "").split(",")
    }


def file_objects(fixture: WorkFixture) -> dict[str, str]:
    root = (
        Path(settings.storage_local_root)
        / "tenants"
        / str(fixture.tenant_id)
        / "rooms"
        / str(fixture.room_id)
    )
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


async def saved_state(fixture: WorkFixture) -> tuple:
    models = (
        RoomFileObject,
        RoomFileVersion,
        RoomFilePublication,
        RoomFileCandidate,
        RoomMessage,
        RoomMessageVersion,
        RoomAssignment,
        RoomCommandReceipt,
        RoomEvent,
    )
    async with fixture.db("manager") as db:
        counts = tuple(
            [
                await db.scalar(
                    select(func.count()).select_from(model).where(model.room_id == fixture.room_id)
                )
                for model in models
            ]
        )
    directory = (
        Path(settings.storage_local_root)
        / "tenants"
        / str(fixture.tenant_id)
        / "rooms"
        / str(fixture.room_id)
        / "file-objects"
    )
    # Creating a temporary object and deleting it would still advance the directory mtime.
    try:
        metadata = await asyncio.to_thread(directory.stat)
        touched = metadata.st_mtime_ns
    except FileNotFoundError:
        touched = None
    return counts, await asyncio.to_thread(file_objects, fixture), touched


async def upload(
    client: httpx.AsyncClient,
    url: str,
    name: str,
    mime: str,
    data: bytes,
    status: int,
    **extra: str,
) -> httpx.Response:
    return await checked(
        client,
        "POST",
        url,
        status,
        content=data,
        headers={
            "Content-Type": mime,
            "X-Room-Filename": quote(name, safe=""),
            "X-Client-Request-Id": str(uuid4()),
            **extra,
        },
    )


async def set_policy(
    fx: WorkFixture, client: httpx.AsyncClient, *, mode: str, action: str, detector: str = "common"
) -> None:
    path = f"/api/tenants/{fx.tenant_id}/guardrails/conversation-gate"
    previous = await checked(client, "GET", path, 200)
    body = {
        **previous.json()["configured"],
        "web_mode": mode,
        "on_detection": action,
        "required_detector": detector,
        "prohibit_original": mode == "enforce",
    }
    updated = await checked(
        client, "PUT", path, 200, json=body, headers={"If-Match": previous.headers["etag"]}
    )
    assert updated.json()["configured"] == body


async def verify_policy(fx: WorkFixture) -> dict:
    async with fx.db("manager") as db:
        db.add(
            TenantRoleGrant(
                tenant_id=fx.tenant_id,
                user_id=fx.manager_id,
                role="admin",
                granted_by=fx.manager_id,
            )
        )
    url = base(fx)
    async with fx.client("manager") as manager:
        before = await saved_state(fx)
        for name, mime, raw, status in (
            ("table.csv", "text/csv", b"a,b\n1,2\n", 415),
            ("note.txt", "application/octet-stream", b"not text", 415),
            ("note.txt", "text/plain", bytes([255, 254, 1]), 422),
            ("images.md", "text/markdown", b"a\x00b", 422),
            ("table.csv", "text/plain", b"a,b", 422),
            ("swapped.md", "text/plain", b"# Notes", 422),
            ("pretend.txt", "text/plain", b"%PDF-1.4\n1 0 obj\n", 422),
            ("a" * 121 + ".txt", "text/plain", b"length", 422),
            ("long.txt", "text/plain", b"x" * 262145, 413),
        ):
            await upload(manager, url, name, mime, raw, status)
        assert await saved_state(fx) == before
        exact = b"x" * 262144
        limit = await upload(manager, url, "a" * 116 + ".txt", "text/plain", exact, 201)
        assert limit.json()["byte_size"] == len(exact)
        assert limit.json()["sha256"] == hashlib.sha256(exact).hexdigest()
        old_data = b"contact-previous@example.com"
        old = (await upload(manager, url, "earlier.txt", "text/plain", old_data, 201)).json()
        read = await checked(manager, "GET", f"{url}/{old['id']}/download", 200)
        assert read.content == old_data
        no_store(read)
        await set_policy(fx, manager, mode="enforce", action="block")
        denied = await checked(manager, "GET", f"{url}/{old['id']}/download", 404)
        assert old_data not in denied.content
        blocked = await saved_state(fx)
        await upload(manager, url, "new.txt", "text/plain", b"person-blocked@example.com", 422)
        await upload(
            manager, url, "blocked-name@example.com.md", "text/markdown", b"Harmless report.\n", 422
        )
        assert await saved_state(fx) == blocked
        await set_policy(fx, manager, mode="enforce", action="redact")
        clean_sources = []
        for name, mime, raw in (
            ("member-room@example.com.txt", "text/plain", b"Send to private-source@example.com"),
            ("notes.md", "text/markdown", b"# Notes\nContact private-notes@example.com.\n"),
        ):
            published = (await upload(manager, url, name, mime, raw, 201)).json()
            expected_id = published["id"]
            assert published["media_type"] == mime
            preview = await checked(manager, "GET", f"{url}/{expected_id}/preview", 200)
            content = await checked(manager, "GET", f"{url}/{expected_id}/download", 200)
            no_store(preview)
            no_store(content)
            assert preview.content == content.content
            assert raw not in content.content
            assert b"@example.com" not in content.content
            assert "@example.com" not in published["name"]
            assert published["sha256"] == hashlib.sha256(content.content).hexdigest()
            assert published["byte_size"] == len(content.content)
            clean_sources.append((raw, published["sha256"]))
        disk = await asyncio.to_thread(file_objects, fx)
        for raw, sha in clean_sources:
            assert sha in disk.values()
            assert hashlib.sha256(raw).hexdigest() not in disk.values()
        await set_policy(fx, manager, mode="enforce", action="block", detector="kr_model")
        paused = await saved_state(fx)
        denied = await upload(manager, url, "unavailable.md", "text/markdown", b"plain report", 503)
        assert denied.json()["error"]["code"] == "CONVERSATION_GATE_DETECTOR_UNAVAILABLE"
        assert await saved_state(fx) == paused
    return {
        "unsupported_before_storage": 9,
        "policy_block_before_storage": 2,
        "detector_failures_before_storage": 1,
        "protected_formats": ["text/plain", "text/markdown"],
        "previous_download_after_tightening": 404,
    }
