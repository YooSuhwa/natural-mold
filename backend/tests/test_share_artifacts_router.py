from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import settings
from app.schemas.conversation import MessageResponse
from app.services.artifact_service import ArtifactDeltaRecorder, ArtifactRuntimeContext
from app.services.artifact_storage import LocalArtifactStorageBackend
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.usefixtures("share_saver")


async def _create_artifact_for_conversation(
    tmp_path: Path,
    *,
    conv_id,
    agent_id,
    assistant_msg_id: str,
    filename: str,
    content: str | bytes,
    linked_message_ids: list[str] | None = None,
) -> tuple[str, str]:
    output_dir = tmp_path / "outputs" / assistant_msg_id
    output_dir.mkdir(parents=True, exist_ok=True)
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=ArtifactRuntimeContext(
            conversation_id=conv_id,
            org_context=unit_context(TEST_USER_ID),
            agent_id=agent_id,
            assistant_msg_id=assistant_msg_id,
            output_dir=output_dir,
            linked_message_ids=linked_message_ids,
        ),
        storage=LocalArtifactStorageBackend(),
    )
    await recorder.prepare()
    (output_dir / filename).write_bytes(content if isinstance(content, bytes) else content.encode())
    events = await recorder.collect_after_tool_result(
        tool_name="execute_in_skill",
        tool_call_id="call-share",
    )
    return str(conv_id), str(events[0]["id"])


async def _create_artifact(
    tmp_path: Path,
    *,
    assistant_msg_id: str,
    filename: str,
    content: str,
    linked_message_ids: list[str] | None = None,
) -> tuple[str, str]:
    conv_id, agent_id = await seed_artifact_conversation()
    return await _create_artifact_for_conversation(
        tmp_path,
        conv_id=conv_id,
        agent_id=agent_id,
        assistant_msg_id=assistant_msg_id,
        filename=filename,
        content=content,
        linked_message_ids=linked_message_ids,
    )


async def _stub_public_share_messages(
    monkeypatch: pytest.MonkeyPatch,
    *,
    conversation_id: str,
    visible_message_ids: list[str],
) -> None:
    messages = [
        MessageResponse(
            id=uuid.UUID(message_id),
            conversation_id=uuid.UUID(conversation_id),
            role="assistant",
            content=f"visible message {index}",
            created_at=datetime.now(UTC),
        )
        for index, message_id in enumerate(visible_message_ids)
    ]

    async def fake_list_messages_from_checkpointer(*_args, **_kwargs):
        return messages

    monkeypatch.setattr(
        "app.routers.shares.chat_service.list_messages_from_checkpointer",
        fake_list_messages_from_checkpointer,
    )


async def _create_shared_artifact(tmp_path: Path, client: AsyncClient) -> tuple[str, str, str]:
    conv_id, artifact_id = await _create_artifact(
        tmp_path,
        assistant_msg_id="share-run-1",
        filename="shared.md",
        content="# Shared\n\npublic",
    )
    share = await client.post(f"/api/conversations/{conv_id}/share")
    assert share.status_code == 200
    return share.json()["share_token"], artifact_id, conv_id


@pytest.mark.asyncio
async def test_legacy_hwpx_layout_is_preview_only_and_requires_current_access(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.artifacts import document_properties, hangul
    from tests.test_studio_hangul_layout import TAB, package

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    conv_id, agent_id = await seed_artifact_conversation()
    visible = str(uuid.uuid4())
    raw = document_properties.hangul(package(TAB), b'<version application="Studio"/>')
    cid, aid = await _create_artifact_for_conversation(
        tmp_path,
        conv_id=conv_id,
        agent_id=agent_id,
        assistant_msg_id="labels",
        filename="도식.hwpx",
        content=raw,
        linked_message_ids=[visible],
    )
    await _stub_public_share_messages(
        monkeypatch, conversation_id=cid, visible_message_ids=[visible]
    )
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]
    owner = f"/api/conversations/{cid}/artifacts/{aid}"
    public = f"/api/shares/{token}/artifacts/{aid}"
    preview = {"render_hwpx": True}
    for base in (owner, f"/api/artifacts/{aid}", public):
        assert (await client.get(base + "/content")).content == raw
        rendered = await client.get(base + "/content", params=preview)
        assert rendered.status_code == 200
        assert "no-store" in rendered.headers["cache-control"]
        result, parts = hangul.section(rendered.content)
        assert result.find(".//{*}drawText//{*}lineseg") is not None
        assert parts == hangul.section(raw)[1]
        assert (await client.get(base + "/download", params=preview)).content == raw
        assert (await client.get(base + "/content")).content == raw
    bad = await client.get(owner + "/content", params={**preview, "version_id": str(uuid.uuid4())})
    assert bad.status_code == 404
    assert (await client.delete(f"/api/conversations/{cid}/share")).status_code == 204
    assert (await client.get(public + "/content", params=preview)).status_code == 404


@pytest.mark.asyncio
async def test_public_share_artifacts_list_and_content(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    conv_id, agent_id = await seed_artifact_conversation()
    visible_message_id = str(uuid.uuid4())
    _, artifact_id = await _create_artifact_for_conversation(
        tmp_path,
        conv_id=conv_id,
        agent_id=agent_id,
        assistant_msg_id="share-run-1",
        filename="shared.md",
        content="# Shared\n\npublic",
        linked_message_ids=[visible_message_id],
    )
    await _stub_public_share_messages(
        monkeypatch,
        conversation_id=str(conv_id),
        visible_message_ids=[visible_message_id],
    )
    share = await client.post(f"/api/conversations/{conv_id}/share")
    assert share.status_code == 200
    token = share.json()["share_token"]

    listed = await client.get(f"/api/shares/{token}/artifacts")
    assert listed.status_code == 200
    listed_item = listed.json()[0]
    public_base_url = f"/api/shares/{token}/artifacts/{artifact_id}"
    assert listed_item["id"] == artifact_id
    for action in ("proposals", "proposals/" + str(uuid.uuid4()) + "/commit"):
        assert (await client.post(public_base_url + "/" + action, json={})).status_code in {
            404,
            405,
        }
    assert (await client.delete(public_base_url)).status_code in {404, 405}
    assert listed_item["url"] == public_base_url
    assert listed_item["preview_url"] == f"{public_base_url}/content"
    assert listed_item["download_url"] == f"{public_base_url}/download"

    detail = await client.get(f"/api/shares/{token}/artifacts/{artifact_id}")
    assert detail.status_code == 200
    assert detail.json()["url"] == public_base_url
    assert detail.json()["preview_url"] == f"{public_base_url}/content"
    assert detail.json()["download_url"] == f"{public_base_url}/download"

    content = await client.get(f"/api/shares/{token}/artifacts/{artifact_id}/content")
    assert content.status_code == 200
    assert content.json()["text"].startswith("# Shared")


@pytest.mark.asyncio
async def test_public_share_artifacts_are_limited_to_visible_snapshot_messages(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    conv_id, agent_id = await seed_artifact_conversation()
    visible_message_id = str(uuid.uuid4())
    hidden_message_id = str(uuid.uuid4())
    _, visible_artifact_id = await _create_artifact_for_conversation(
        tmp_path,
        conv_id=conv_id,
        agent_id=agent_id,
        assistant_msg_id="visible-run",
        filename="visible.md",
        content="# Visible",
        linked_message_ids=[visible_message_id],
    )
    _, hidden_artifact_id = await _create_artifact_for_conversation(
        tmp_path,
        conv_id=conv_id,
        agent_id=agent_id,
        assistant_msg_id="hidden-run",
        filename="hidden.md",
        content="# Hidden",
        linked_message_ids=[hidden_message_id],
    )
    await _stub_public_share_messages(
        monkeypatch,
        conversation_id=str(conv_id),
        visible_message_ids=[visible_message_id],
    )
    token = (await client.post(f"/api/conversations/{conv_id}/share")).json()["share_token"]

    listed = await client.get(f"/api/shares/{token}/artifacts")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [visible_artifact_id]

    detail = await client.get(f"/api/shares/{token}/artifacts/{hidden_artifact_id}")
    content = await client.get(f"/api/shares/{token}/artifacts/{hidden_artifact_id}/content")
    download = await client.get(f"/api/shares/{token}/artifacts/{hidden_artifact_id}/download")

    assert detail.status_code == 404
    assert content.status_code == 404
    assert download.status_code == 404


@pytest.mark.asyncio
async def test_public_share_artifact_download_is_scoped_to_shared_conversation(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    token, _artifact_id, conv_id = await _create_shared_artifact(tmp_path, client)
    await _stub_public_share_messages(
        monkeypatch,
        conversation_id=conv_id,
        visible_message_ids=[],
    )
    _other_conv_id, other_artifact_id = await _create_artifact(
        tmp_path,
        assistant_msg_id="other-conversation-run",
        filename="private.md",
        content="private",
    )

    blocked = await client.get(f"/api/shares/{token}/artifacts/{other_artifact_id}/download")

    assert blocked.status_code == 404


async def _edit_file(client: AsyncClient, cid: str, aid: str, before: str, after: str) -> None:
    url = f"/api/artifacts/{aid}"
    versions = (await client.get(f"{url}/versions")).json()["items"]
    proposed = await client.post(
        f"{url}/proposals",
        json={
            "mode": "edit",
            "target_conversation_id": cid,
            "base_version_id": versions[0]["version_id"],
            "request_id": str(uuid.uuid4()),
            "changes": [{"op": "replace", "before": before, "value": after}],
        },
    )
    assert proposed.status_code == 202, proposed.text
    proposal = proposed.json()
    saved = await client.post(
        f"{url}/proposals/{proposal['proposal_id']}/commit",
        json={key: proposal[key] for key in ("request_id", "base_version_id", "digest")},
    )
    assert saved.status_code == 201, saved.text


async def test_an_edited_file_stays_private_until_the_owner_publishes_again(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    message = str(uuid.uuid4())
    cid, aid = await _create_artifact(
        tmp_path,
        assistant_msg_id="shared-then-edited",
        filename="report.md",
        content="shared text",
        linked_message_ids=[message],
    )
    await _stub_public_share_messages(
        monkeypatch, conversation_id=cid, visible_message_ids=[message]
    )
    share = f"/api/conversations/{cid}/share"
    token = (await client.post(share)).json()["share_token"]
    public_file = f"/api/shares/{token}/artifacts/{aid}/download"
    assert (await client.get(share)).json()["has_unpublished_changes"] is False

    await _edit_file(client, cid, aid, "shared text", "later text")

    assert (await client.get(public_file)).content == b"shared text"
    assert (await client.get(share)).json()["has_unpublished_changes"] is True
    assert (await client.put(share)).status_code == 200
    assert (await client.get(public_file)).content == b"later text"
    assert (await client.get(share)).json()["has_unpublished_changes"] is False


@pytest.mark.asyncio
async def test_public_share_artifacts_respect_revoke(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    conv_id, agent_id = await seed_artifact_conversation()
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    recorder = ArtifactDeltaRecorder(
        session_factory=TestSession,
        context=ArtifactRuntimeContext(
            conversation_id=conv_id,
            org_context=unit_context(TEST_USER_ID),
            agent_id=agent_id,
            assistant_msg_id="share-run-revoke",
            output_dir=output_dir,
        ),
        storage=LocalArtifactStorageBackend(),
    )
    await recorder.prepare()
    (output_dir / "revoked.md").write_text("revoked", encoding="utf-8")
    await recorder.collect_after_tool_result(
        tool_name="execute_in_skill",
        tool_call_id="call-share",
    )
    token = (await client.post(f"/api/conversations/{conv_id}/share")).json()["share_token"]

    revoke = await client.delete(f"/api/conversations/{conv_id}/share")
    assert revoke.status_code == 204

    listed = await client.get(f"/api/shares/{token}/artifacts")
    assert listed.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("leaving", ["creator", "recipient", "disabled"])
async def test_public_snapshot_and_file_recheck_creator_membership(
    client, tmp_path, monkeypatch, leaving
):
    from app.authz.private_actor import require_private_actor
    from app.dependencies import CurrentUser
    from app.exceptions import AppError
    from app.models.organization import OrganizationMember
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, ensure_unit_scope

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    recipient = uuid.uuid4()
    async with TestSession() as session:
        viewer = await ensure_unit_scope(
            session,
            CurrentUser(
                id=recipient, email="reader@example.org", name="Reader", is_super_user=False
            ),
        )
        await session.commit()
    message = str(uuid.uuid4())
    cid, aid = await _create_artifact(
        tmp_path,
        assistant_msg_id="shared",
        filename="report.md",
        content="# Share",
        linked_message_ids=[message],
    )
    await _stub_public_share_messages(
        monkeypatch, conversation_id=cid, visible_message_ids=[message]
    )
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]
    root = f"/api/shares/{token}"
    file = root + f"/artifacts/{aid}"
    paths = [
        root,
        root + "/messages",
        root + "/artifacts",
        file,
        file + "/content",
        file + "/download",
    ]
    for path in paths:
        result = await client.get(path)
        assert result.status_code == 200, path
        assert "no-store" in result.headers.get("cache-control", ""), path
    who = recipient if leaving == "recipient" else TEST_USER_ID
    async with TestSession() as session:
        if leaving == "disabled":
            from app.models.user import User

            account = await session.get_one(User, who)
            account.is_active = False
        else:
            membership = await session.get_one(OrganizationMember, (TEST_ORG_ID, who))
            membership.status = "removed"
        await session.commit()
    async with TestSession() as session:
        with pytest.raises(AppError):
            await require_private_actor(
                session, viewer if leaving == "recipient" else unit_context(TEST_USER_ID)
            )
    for path in paths:
        assert (await client.get(path)).status_code == (200 if leaving == "recipient" else 404), (
            path
        )
    if leaving == "recipient":
        assert (await client.delete(f"/api/conversations/{cid}/share")).status_code == 204
        for path in paths:
            assert (await client.get(path)).status_code == 404
