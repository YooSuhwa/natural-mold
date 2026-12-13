"""Personal file APIs cannot read uploads or working files from a hidden Room task."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import private_attachment_predicate
from app.config import settings
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.message_attachment import MessageAttachment
from app.models.room_work_execution import RoomExecutionBinding
from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from app.services.room_work import admit_room_request
from tests.authz.unit_scope_fixture import unit_context
from tests.login_fixture import fixture_csrf
from tests.rooms.direct_work_fixture import make_direct_work
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_chat_resource_context_support import (
    resource_context_resolver,
    seed_resource_context,
)


async def test_personal_file_paths_skip_working_files_of_an_admitted_room_task(
    raw_client: AsyncClient, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_direct_work(db)
    agent_id = work.agents[0].id
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=[agent_id], authz=work.authz
    )
    hidden = (
        await db.scalars(
            select(RoomExecutionBinding.conversation_id).where(
                RoomExecutionBinding.request_id == request.id
            )
        )
    ).one()
    await db.commit()
    await _sign_in(raw_client)
    csrf = fixture_csrf(work.actor.user_id)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    created = await raw_client.post(
        f"/api/agents/{agent_id}/conversations",
        headers={"X-CSRF-Token": csrf},
        json={"title": "Personal working files"},
    )
    assert created.status_code == 201, created.text
    personal = UUID(created.json()["id"])
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path))
    for conversation_id, contents in ((hidden, "Room file"), (personal, "Personal file")):
        folder = tmp_path / str(conversation_id)
        await asyncio.to_thread(folder.mkdir)
        await asyncio.to_thread((folder / "summary.txt").write_text, contents, encoding="utf8")
    private = f"/api/conversations/{personal}/files"
    assert (await raw_client.get(f"{private}/summary.txt")).text == "Personal file"
    for path in ("", "/summary.txt", "/summary.txt?variant=preview"):
        denied = await raw_client.get(f"/api/conversations/{hidden}/files{path}")
        missing = await raw_client.get(f"/api/conversations/{uuid4()}/files{path}")
        assert denied.status_code == missing.status_code == 404
        assert denied.json()["error"]["code"] == missing.json()["error"]["code"]


async def test_private_file_paths_distinguish_unlinked_personal_and_room_uploads(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    seeded = await seed_resource_context(db)
    context = unit_context(seeded.user.id)
    room = Conversation(
        agent_id=seeded.agent.id,
        agent_name_snapshot=seeded.agent.name,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        source=ROOM_SOURCE,
        last_activity_at=datetime.now(UTC),
    )
    db.add(room)
    await db.commit()
    await _sign_in(raw_client)
    csrf = fixture_csrf(context.user_id)
    raw_client.cookies.set(settings.cookie_name_csrf, csrf)
    ids: dict[str, UUID] = {}
    for label in ("draft", "personal", "room"):
        sent = await raw_client.post(
            "/api/uploads",
            headers={"X-CSRF-Token": csrf},
            files={"file": (f"{label}.txt", label.encode(), "text/plain")},
        )
        assert sent.status_code == 201, sent.text
        ids[label] = UUID(sent.json()["id"])

    for label, conversation in (("personal", seeded.conversation), ("room", room)):
        row = await db.get(MessageAttachment, ids[label])
        assert row is not None
        row.conversation_id = conversation.id
        row.message_id = str(uuid4())
    await db.commit()

    visible = await db.scalars(
        select(MessageAttachment.id).where(private_attachment_predicate(context))
    )
    assert set(visible) == {ids["draft"], ids["personal"]}
    for label in ("draft", "personal"):
        path = f"/api/uploads/{ids[label]}"
        download = await raw_client.get(path)
        assert download.status_code == 200
        assert download.content == label.encode()
        preview = await raw_client.get(path + "/content")
        assert preview.status_code == 200
        assert preview.json()["text"] == label

    absent = uuid4()
    for suffix in ("", "/content"):
        hidden = await raw_client.get(f"/api/uploads/{ids['room']}{suffix}")
        missing = await raw_client.get(f"/api/uploads/{absent}{suffix}")
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json()["error"]["code"] == missing.json()["error"]["code"] == "FILE_NOT_FOUND"

    resolver = resource_context_resolver(db, seeded, tmp_path)
    personal = await resolver.resolve(
        ChatResourceContextRequest(
            resources=[ChatResourceReference(kind="file", id=ids["personal"])]
        )
    )
    assert personal.resources[0].text == "personal"
    with pytest.raises(ResourceContextNotFoundError):
        await resolver.resolve(
            ChatResourceContextRequest(
                resources=[ChatResourceReference(kind="file", id=ids["room"])]
            )
        )
