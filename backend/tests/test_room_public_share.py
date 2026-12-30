from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.conversation import Conversation
from app.models.share_link import ShareLink
from app.services import share_cache
from tests.test_share_artifacts_router import _create_artifact, _stub_public_share_messages

pytestmark = pytest.mark.usefixtures("share_saver")


async def test_cached_personal_share_cannot_serve_a_room_conversation(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    message_id = str(uuid4())
    conversation_id, artifact_id = await _create_artifact(
        tmp_path,
        assistant_msg_id="shared-result",
        filename="notes.md",
        content="Shared notes",
        linked_message_ids=[message_id],
    )
    await _stub_public_share_messages(
        monkeypatch, conversation_id=conversation_id, visible_message_ids=[message_id]
    )
    share = await client.post(f"/api/conversations/{conversation_id}/share")
    assert share.status_code == 200
    token = share.json()["share_token"]
    public = f"/api/shares/{token}"
    artifact = f"{public}/artifacts/{artifact_id}"
    download = f"{artifact}/download"
    paths = (
        public,
        f"{public}/messages",
        f"{public}/artifacts",
        artifact,
        f"{artifact}/content",
        download,
    )
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 200, path
        if path == download:
            assert response.content == b"Shared notes"
    conversation = await db.get(Conversation, UUID(conversation_id))
    assert conversation is not None
    link = await db.scalar(select(ShareLink).where(ShareLink.share_token == token))
    assert link is not None
    assert share_cache.get_snapshot(token, link.edition) is not None
    assert share_cache.get_envelope(token, link.edition) is not None

    conversation.source = "room"
    await db.commit()
    for path in paths:
        denied = await client.get(path)
        assert denied.status_code == 404, path
        assert denied.json()["error"]["code"] == "SHARE_NOT_FOUND"
