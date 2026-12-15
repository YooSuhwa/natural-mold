from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import settings
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.model import Model
from app.models.user import User
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession


async def _create_artifact(
    tmp_path: Path, *, name: str = "report.md", text: str | bytes = "# Artifact\n\nhello"
) -> tuple[str, str]:
    conv_id, agent_id = await seed_artifact_conversation()
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=ArtifactRuntimeContext(
            conversation_id=conv_id,
            org_context=unit_context(TEST_USER_ID),
            agent_id=agent_id,
            assistant_msg_id="router-run-1",
            output_dir=output_dir,
        ),
        storage=LocalArtifactStorageBackend(),
    )
    await recorder.prepare()
    (output_dir / name).write_bytes(text.encode() if isinstance(text, str) else text)
    events = await recorder.collect_after_tool_result(
        tool_name="execute_in_skill",
        tool_call_id="call-router",
    )
    return str(conv_id), str(events[0]["id"])


@pytest.mark.asyncio
async def test_same_run_write_then_edit_remains_recordable(tmp_path: Path) -> None:
    conv_id, agent_id = await seed_artifact_conversation()
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=ArtifactRuntimeContext(
            conversation_id=conv_id,
            org_context=unit_context(TEST_USER_ID),
            agent_id=agent_id,
            assistant_msg_id="stored-artifact-write-run",
            output_dir=output_dir,
        ),
        storage=LocalArtifactStorageBackend(tmp_path / "artifacts"),
    )
    await recorder.prepare()
    report = output_dir / "report.md"
    report.write_text("v1", encoding="utf-8")

    created = await recorder.collect_after_tool_result(
        tool_name="write_file",
        tool_call_id="call-write",
    )
    report.write_text("v2", encoding="utf-8")
    updated = await recorder.collect_after_tool_result(
        tool_name="edit_file",
        tool_call_id="call-edit",
    )

    assert [event["op"] for event in created] == ["created"]
    assert [event["op"] for event in updated] == ["updated"]
    assert updated[0]["id"] == created[0]["id"]
    assert updated[0]["version_number"] == 2


@pytest.mark.asyncio
async def test_hwpx_preview_verifies_the_version_even_for_unmodified_documents(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_studio_hangul_layout import TAB, package

    root = tmp_path / "artifacts"
    monkeypatch.setattr(settings, "artifact_storage_dir", str(root))
    data = package(TAB)
    cid, aid = await _create_artifact(tmp_path, name="form.hwpx", text=data)
    url = f"/api/conversations/{cid}/artifacts/{aid}/content?render_hwpx=true"
    assert (await client.get(url)).content == data
    (stored,) = root.rglob("form.hwpx")
    stored.write_bytes(data[:-1] + b"!")
    assert (await client.get(url)).status_code == 404
    other = stored.with_name("other.hwpx")
    other.write_bytes(data)
    stored.unlink()
    stored.symlink_to(other)
    assert (await client.get(url)).status_code == 404


@pytest.mark.asyncio
async def test_conversation_artifact_content_and_download(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    conv_id, artifact_id = await _create_artifact(tmp_path)

    listed = await client.get(f"/api/conversations/{conv_id}/artifacts")
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == artifact_id
    assert listed.json()[0]["path"] == "report.md"

    content = await client.get(f"/api/conversations/{conv_id}/artifacts/{artifact_id}/content")
    assert content.status_code == 200
    assert content.json()["text"].startswith("# Artifact")
    assert content.json()["truncated"] is False

    downloaded = await client.get(f"/api/conversations/{conv_id}/artifacts/{artifact_id}/download")
    assert downloaded.status_code == 200
    assert downloaded.text.startswith("# Artifact")
    assert "report.md" in downloaded.headers["content-disposition"]


@pytest.mark.asyncio
async def test_artifact_library_filters_favorite_opened_and_stats(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    _, artifact_id = await _create_artifact(tmp_path, name="chart.csv")

    page = await client.get("/api/artifacts", params={"q": "chart", "kind": "data"})
    assert page.status_code == 200
    assert page.json()["items"][0]["id"] == artifact_id

    favorite = await client.patch(f"/api/artifacts/{artifact_id}", json={"is_favorite": True})
    assert favorite.status_code == 200
    assert favorite.json()["is_favorite"] is True

    opened = await client.post(f"/api/artifacts/{artifact_id}/opened")
    assert opened.status_code == 200
    assert opened.json()["preview_count"] == 1

    stats = await client.get("/api/artifacts/stats")
    assert stats.status_code == 200
    assert stats.json()["total_count"] == 1
    assert stats.json()["favorite_count"] == 1
    assert stats.json()["by_kind"][0]["kind"] == "data"


@pytest.mark.asyncio
async def test_conversation_artifact_list_hides_other_user_conversation(
    client: AsyncClient,
    db,
) -> None:
    other_user = User(
        id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        email="other@test.com",
        name="Other",
    )
    model = Model(provider="openai", model_name="gpt-4o-mini", display_name="GPT-4o mini")
    db.add_all([other_user, model])
    await db.flush()
    agent = Agent(
        user_id=other_user.id,
        name="Other agent",
        description=None,
        system_prompt="Other",
        model_id=model.id,
        status="active",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    conv = Conversation(
        agent_id=agent.id,
        title="Other conversation",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(conv)
    await db.commit()

    response = await client.get(f"/api/conversations/{conv.id}/artifacts")

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_conversation_artifact_list_skips_versionless_artifacts(
    client: AsyncClient,
    db,
) -> None:
    conv_id, agent_id = await seed_artifact_conversation()
    db.add(
        ConversationArtifact(
            id=uuid.uuid4(),
            user_id=TEST_USER_ID,
            agent_id=agent_id,
            conversation_id=conv_id,
            assistant_msg_id="run-versionless",
            logical_path="missing-version.md",
            display_name="missing-version.md",
            extension="md",
            mime_type="text/markdown",
            artifact_kind="markdown",
            size_bytes=12,
            sha256="f" * 64,
            status="ready",
            metadata_json={},
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
    )
    await db.commit()

    response = await client.get(f"/api/conversations/{conv_id}/artifacts")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.asyncio
async def test_legacy_conversation_file_endpoint_hides_other_user_file(
    client: AsyncClient,
    db,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path / "conversations"))
    other_user = User(
        id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        email="other-file@test.com",
        name="Other File",
    )
    model = Model(provider="openai", model_name="gpt-4o-mini", display_name="GPT-4o mini")
    db.add_all([other_user, model])
    await db.flush()
    agent = Agent(
        user_id=other_user.id,
        name="Other file agent",
        description=None,
        system_prompt="Other",
        model_id=model.id,
        status="active",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    conv = Conversation(
        agent_id=agent.id,
        title="Other file conversation",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(conv)
    await db.commit()
    output_dir = tmp_path / "conversations" / str(conv.id)
    output_dir.mkdir(parents=True)
    (output_dir / "secret.txt").write_text("secret", encoding="utf-8")

    response = await client.get(f"/api/conversations/{conv.id}/files/secret.txt")

    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["report.html", "report.md"])
async def test_full_text_preserves_selected_version_and_preview_boundary(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
):
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "artifact_preview_max_text_bytes", 5)
    original = "한글 본문과 마지막 값 END-673"
    conv, artifact = await _create_artifact(tmp_path, name=name, text=original)
    base = f"/api/conversations/{conv}/artifacts"
    info = (await client.get(base)).json()[0]
    for route in (f"{base}/{artifact}/content", f"/api/artifacts/{artifact}/content"):
        params = {"version_id": info["version_id"]}
        preview = (await client.get(route, params=params)).json()
        assert preview["text"] == "한" and preview["truncated"]
        full = await client.get(route, params={**params, "full_text": True})
        assert full.content == original.encode()
        assert full.headers["content-type"].startswith("text/plain")
        assert full.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in full.headers["cache-control"]
        assert "attachment" in full.headers["content-disposition"]
        missing = await client.get(
            route, params={"version_id": str(uuid.uuid4()), "full_text": True}
        )
        assert missing.status_code == 404
    assert (await client.get(base)).json()[0]["download_count"] == info["download_count"]
