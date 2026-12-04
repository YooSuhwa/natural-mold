"""Personal file readers against same-owner artifacts and uploads in two conversation sources."""

# ruff: noqa: S101 -- assertions are the acceptance criteria for this scenario.
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import httpx
from room_http import checked
from sqlalchemy import select

from app.config import settings
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.message_attachment import MessageAttachment
from app.models.room_work_execution import RoomExecutionBinding
from app.services.artifact_storage import get_artifact_storage_backend

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


@dataclass(frozen=True)
class Files:
    conversation: UUID
    artifact: UUID
    upload: UUID
    name: str
    content: bytes


@dataclass(frozen=True)
class FileControls:
    private: Files
    room: Files


async def _seed_files(
    fx: WorkFixture, client: httpx.AsyncClient, cid: UUID, agent_id: UUID, label: str
) -> Files:
    # The 3-2 lane has no user-facing room file writer. Seed both version records with
    # identical metadata using the real object store. All reads below use the normal API.
    name = f"synthetic-{label}-{uuid4().hex}.txt"
    content = f"Synthetic {label} file.".encode()
    created = await checked(
        client,
        "POST",
        "/api/uploads",
        201,
        files={"file": (name, content, "text/plain")},
    )
    upload_id = UUID(created.json()["id"])
    artifact_id, version_id = uuid4(), uuid4()
    output = Path(settings.conversation_output_dir) / str(cid) / name
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as data:
        data.write(content)
    obj = await get_artifact_storage_backend().put_file(
        conversation_id=cid,
        artifact_id=artifact_id,
        version_number=1,
        display_name=name,
        source_path=output,
        tenant_id=fx.tenant_id,
        object_version_id=version_id,
    )
    digest = hashlib.sha256(content).hexdigest()
    msg = str(uuid4())
    async with fx.db() as db:
        row = await db.get_one(MessageAttachment, upload_id)
        assert row.conversation_id is None
        assert row.user_id == fx.requester_id
        row.conversation_id = cid
        row.message_id = msg
        artifact = ConversationArtifact(
            id=artifact_id,
            tenant_id=fx.tenant_id,
            org_id=fx.org_id,
            user_id=fx.requester_id,
            agent_id=agent_id,
            conversation_id=cid,
            assistant_msg_id=msg,
            logical_path=name,
            display_name=name,
            extension="txt",
            mime_type="text/plain",
            artifact_kind="document",
            size_bytes=len(content),
            sha256=digest,
            current_version_id=version_id,
        )
        db.add(artifact)
        await db.flush()
        db.add(
            ArtifactVersion(
                id=version_id,
                artifact_id=artifact_id,
                version_number=1,
                storage_provider=obj.storage_provider,
                bucket=obj.bucket,
                object_key=obj.object_key,
                original_filename=name,
                size_bytes=len(content),
                sha256=digest,
            )
        )
    return Files(cid, artifact_id, upload_id, name, content)


async def prepare_file_controls(fixture: WorkFixture, hidden_conversation_id: UUID) -> FileControls:
    async with fixture.db() as db:
        agent_id = (
            await db.scalars(
                select(RoomExecutionBinding.agent_id)
                .join(
                    Conversation,
                    Conversation.id == RoomExecutionBinding.conversation_id,
                )
                .where(
                    RoomExecutionBinding.conversation_id == hidden_conversation_id,
                    RoomExecutionBinding.room_id == fixture.room_id,
                    RoomExecutionBinding.requester_user_id == fixture.requester_id,
                    Conversation.source == ROOM_SOURCE,
                    Conversation.user_id == fixture.requester_id,
                )
            )
        ).one()
    async with fixture.client() as client:
        private = await checked(
            client, "POST", f"/api/agents/{agent_id}/conversations", 201, json={}
        )
        first = await _seed_files(fixture, client, UUID(private.json()["id"]), agent_id, "private")
        second = await _seed_files(fixture, client, hidden_conversation_id, agent_id, "room")
    return FileControls(first, second)


async def verify_file_controls(fixture: WorkFixture, controls: FileControls) -> dict:
    """Run again after revoke and rejoin using fresh authenticated requests."""
    private, room = controls.private, controls.room
    missing = uuid4()
    async with fixture.client() as client:
        for file in (private, room):
            expected = 200 if file == private else 404
            for template, preview in (
                ("/api/uploads/{upload}", False),
                ("/api/uploads/{upload}/content", True),
                ("/api/artifacts/{artifact}/download", False),
                ("/api/artifacts/{artifact}/content", True),
                ("/api/conversations/{cid}/files/{name}", False),
                ("/api/conversations/{cid}/files/{name}?variant=preview", False),
            ):
                path = template.format(
                    upload=file.upload,
                    artifact=file.artifact,
                    cid=file.conversation,
                    name=file.name,
                )
                response = await checked(client, "GET", path, expected)
                if file == private:
                    assert (
                        response.json()["text"].encode() if preview else response.content
                    ) == file.content
                else:
                    absent_path = template.format(
                        upload=missing, artifact=missing, cid=missing, name=file.name
                    )
                    absent = await checked(client, "GET", absent_path, 404)
                    assert response.json()["error"]["code"] == absent.json()["error"]["code"]
                    assert room.content not in response.content
        listing = await checked(
            client, "GET", f"/api/conversations/{private.conversation}/files", 200
        )
        assert {(item["source"], item["id"]) for item in listing.json()} == {
            ("attached", str(private.upload)),
            ("generated", str(private.artifact)),
        }
        await checked(client, "GET", f"/api/conversations/{room.conversation}/files", 404)
        for file, expected_ids in ((private, [str(private.artifact)]), (room, [])):
            page = await checked(client, "GET", "/api/artifacts", 200, params={"q": file.name})
            assert [item["id"] for item in page.json()["items"]] == expected_ids
    return {
        "private_bytes_and_previews": 6,
        "room_file_reads_matching_missing": 6,
        "private_attachment_and_artifact_listed": True,
        "room_file_list_hidden": True,
        "room_artifact_search_hits": 0,
        "fixture": "synthetic uploads and stored artifact versions linked to real conversations",
    }
