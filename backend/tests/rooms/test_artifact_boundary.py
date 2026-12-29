"""An internal room file cannot be discovered or reused through the personal artifact library."""

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.published_conversation import PublishedConversationContext
from app.config import settings
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.schemas.artifact import ArtifactSummary
from app.schemas.chat_resource_context import ChatResourceReference
from app.services import artifact_service, share_service, trace_storage
from app.services.artifact_storage import get_artifact_storage_backend
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from app.services.chat_resource_context_sources import (
    ArtifactSourceRequest,
    ResourceContextScope,
    load_artifact_source,
)
from app.services.conversation_run_creation_persistence import finalize_run_outputs_for_status
from app.services.conversation_stream_persistence import finalize_trace
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.test_independent_job_authority import delegation as delegation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.login_fixture import fixture_csrf
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_builder_router import _seed as seed_builder


async def record(
    directory: Path,
    context: OrgContext,
    conversation_id: UUID,
    agent_id: UUID,
    run_id: UUID,
    filename: str,
) -> ArtifactSummary:
    await asyncio.to_thread(directory.mkdir)
    recorder = artifact_service.ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=artifact_service.ArtifactRuntimeContext(
            conversation_id, context, agent_id, str(run_id), directory
        ),
    )
    await recorder.prepare()
    await asyncio.to_thread((directory / filename).write_text, filename, encoding="utf-8")
    (event,) = await recorder.collect_after_tool_result(tool_name="write_file", tool_call_id="f")
    return ArtifactSummary.model_validate(event)


async def test_authorized_dedicated_builder_files_stay_readable(
    client: AsyncClient, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    await seed_builder(db)
    created = await client.post(
        "/api/builder",
        json={"user_request": "Build a test agent", "client_request_id": str(uuid4())},
    )
    assert created.status_code == 201
    session_id = created.json()["id"]
    bound = await client.put(f"/api/builder/{session_id}/conversation")
    assert bound.status_code == 200, bound.text
    conversation = await db.get_one(Conversation, UUID(bound.json()["conversation_id"]))
    assert conversation.agent_id is not None
    artifact = await record(
        tmp_path / "builder",
        unit_context(TEST_USER_ID),
        conversation.id,
        conversation.agent_id,
        uuid4(),
        "builder.md",
    )
    page = await client.get("/api/artifacts", params={"conversation_id": str(conversation.id)})
    assert page.status_code == 200
    assert [item["id"] for item in page.json()["items"]] == [str(artifact.id)]
    assert (await client.get(f"/api/artifacts/{artifact.id}/download")).content == b"builder.md"


@pytest.fixture
async def files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> tuple[ArtifactSummary, ArtifactSummary]:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, agent_id = await seed_artifact_conversation()
    personal = await db.get(Conversation, cid)
    assert personal
    other = Conversation(
        agent_id=agent_id,
        user_id=personal.user_id,
        tenant_id=personal.tenant_id,
        org_id=personal.org_id,
        agent_name_snapshot=personal.agent_name_snapshot,
        title="Synthetic room file fixture",
        last_activity_at=personal.last_activity_at,
    )
    db.add(other)
    await db.commit()

    context = unit_context(TEST_USER_ID)
    return (
        await record(tmp_path / "personal", context, cid, agent_id, uuid4(), "personal.md"),
        await record(tmp_path / "hidden", context, other.id, agent_id, uuid4(), "internal.csv"),
    )


@pytest.mark.parametrize("worker_finalizes", [True, False])
async def test_terminal_room_trace_keeps_personal_artifacts_untouched(
    db: AsyncSession, files: tuple[ArtifactSummary, ArtifactSummary], worker_finalizes: bool
) -> None:
    personal, hidden = files
    room = await db.get_one(Conversation, hidden.conversation_id)
    room.source = ROOM_SOURCE
    actor = unit_context(TEST_USER_ID)
    for file in (personal, hidden):
        run = ConversationRun(
            id=UUID(file.assistant_msg_id),
            conversation_id=file.conversation_id,
            agent_id=file.agent_id,
            user_id=actor.user_id,
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            source="chat",
            run_source="CHAT",
            status="failed",
        )
        db.add(run)
        await trace_storage.append_events(
            db,
            conversation_id=file.conversation_id,
            assistant_msg_id=file.assistant_msg_id,
            events_chunk=[{"id": str(uuid4()), "event": "status", "data": {}}],
        )
        await db.commit()
        message_id = str(uuid4())
        if worker_finalizes:
            await finalize_trace(
                file.conversation_id,
                file.assistant_msg_id,
                [],
                [message_id],
                [],
                success=False,
                run_status="failed",
                tenant=actor,
            )
        else:
            await finalize_run_outputs_for_status(db, run, "failed")
            await db.commit()
        artifact = await db.get_one(ConversationArtifact, file.id, populate_existing=True)
        assert artifact.status == ("ready" if file is hidden else "failed")
        assert artifact.linked_message_ids == (
            [message_id] if file is personal and worker_finalizes else file.linked_message_ids
        )
        trace = await trace_storage.get_trace_by_msg_id(db, file.assistant_msg_id)
        assert trace is not None and trace.status == "failed"


async def test_room_file_omitted_before_library_pagination_and_denied_by_id(
    raw_client: AsyncClient, db: AsyncSession, files: tuple[ArtifactSummary, ArtifactSummary]
) -> None:
    personal, hidden = files
    client = raw_client
    await _sign_in(client)
    csrf = fixture_csrf(TEST_USER_ID)
    client.cookies.set(settings.cookie_name_csrf, csrf)
    client.headers["X-CSRF-Token"] = csrf
    library = "/api/artifacts"
    personal_url, hidden_url = (f"{library}/{file.id}" for file in files)
    for path in (personal_url, hidden_url):
        assert (await client.patch(path, json={"is_favorite": True})).status_code == 200
        assert (await client.post(f"{path}/opened")).json()["preview_count"] == 1
    conversation = await db.get(Conversation, hidden.conversation_id)
    assert conversation
    conversation.source = ROOM_SOURCE
    await db.commit()

    page = await client.get(library, params={"limit": 1})
    assert page.status_code == 200
    assert [item["id"] for item in page.json()["items"]] == [str(personal.id)]
    assert page.json()["next_cursor"] is None
    assert page.json()["has_more"] is False
    recent = await client.get(f"{library}/recent", params={"limit": 1})
    assert recent.status_code == 200
    assert [item["id"] for item in recent.json()] == [str(personal.id)]
    stats = await client.get(f"{library}/stats")
    assert stats.status_code == 200
    assert stats.json() == {
        "total_count": 1,
        "total_size_bytes": personal.size_bytes,
        "favorite_count": 1,
        "recent_count_7d": 1,
        "by_kind": [
            {"kind": personal.artifact_kind, "count": 1, "size_bytes": personal.size_bytes}
        ],
    }
    assert (await client.get(library, params={"q": hidden.display_name})).json()["items"] == []
    visible = await client.get(library, params={"conversation_id": str(personal.conversation_id)})
    assert [item["id"] for item in visible.json()["items"]] == [str(personal.id)]
    unknown = await client.get(library, params={"conversation_id": str(uuid4())})
    denied = await client.get(library, params={"conversation_id": str(hidden.conversation_id)})
    assert denied.status_code == unknown.status_code == 404
    assert denied.json()["error"]["code"] == unknown.json()["error"]["code"]

    assert (await client.get(f"{personal_url}/content")).json()["text"] == personal.display_name
    assert (await client.get(f"{personal_url}/download")).text == personal.display_name
    local_url = f"/api/conversations/{hidden.conversation_id}/artifacts/{hidden.id}"
    for method, url, body in (
        ("GET", f"{hidden_url}/content", None),
        ("GET", f"{hidden_url}/download", None),
        ("POST", f"{hidden_url}/opened", None),
        ("PATCH", hidden_url, {"is_favorite": False}),
        ("GET", local_url, None),
        ("GET", f"{local_url}/content", None),
        ("GET", f"{local_url}/download", None),
        ("DELETE", local_url, None),
    ):
        response = await client.request(method, url, json=body)
        assert response.status_code == 404, (method, url, response.text)
    row = await db.get(ConversationArtifact, hidden.id, populate_existing=True)
    assert row
    assert (row.status, row.is_favorite, row.preview_count, row.download_count) == (
        "ready",
        True,
        1,
        0,
    )


async def test_room_file_rechecks_a_pinned_version_and_previously_redeemed_publication(
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delegation: tuple[OrgContext, ConversationRun, ConversationRun, IndependentChatJob],
) -> None:
    context, parent, child, job = delegation
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    personal = await record(
        tmp_path / "parent",
        context,
        job.parent_conversation_id,
        job.parent_agent_id,
        parent.id,
        "parent.txt",
    )
    hidden = await record(
        tmp_path / "child",
        context,
        job.child_conversation_id,
        job.child_agent_id,
        child.id,
        "child.txt",
    )
    scope = ResourceContextScope(context, job.parent_agent_id, personal.conversation_id)
    storage = get_artifact_storage_backend()
    personal_pin, hidden_pin = (
        ArtifactSourceRequest(
            ChatResourceReference(kind="artifact", id=file.id, version_id=file.version_id), storage
        )
        for file in (personal, hidden)
    )
    assert (
        await load_artifact_source(db, scope, hidden_pin)
    ).reference.version_id == hidden.version_id

    conversation = await db.get(Conversation, hidden.conversation_id)
    assert conversation
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)
    link = await share_service.create_or_get_active_share(db, conversation, context)
    share = await share_service.load_share_with_conversation_and_agent(db, link.share_token)
    assert share and isinstance(share.context, PublishedConversationContext)
    download = await artifact_service.get_artifact_download_path(
        db, context=share.context, artifact_id=hidden.id
    )
    assert download[1].id == hidden.version_id
    assert await asyncio.to_thread(download[2].read_text, encoding="utf-8") == hidden.display_name
    with pytest.raises(artifact_service.ArtifactNotFoundError):
        await artifact_service.get_artifact_download_path(
            db, context=share.context, artifact_id=personal.id
        )

    conversation.source = ROOM_SOURCE
    await db.commit()
    assert (
        await load_artifact_source(db, scope, personal_pin)
    ).reference.version_id == personal.version_id
    with pytest.raises(ResourceContextNotFoundError):
        await load_artifact_source(db, scope, hidden_pin)
    with pytest.raises(artifact_service.ArtifactNotFoundError):
        await artifact_service.get_artifact_download_path(
            db, context=share.context, artifact_id=hidden.id
        )
