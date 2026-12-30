import uuid
from datetime import timedelta

import pytest
from sqlalchemy import null, select, update

from app.config import settings
from app.models.share_link import ShareLink
from tests.conftest import TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_share_artifacts_router import _create_artifact, _stub_public_share_messages

pytestmark = pytest.mark.usefixtures("share_saver")


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["public", "card", "legacy", "predates_file"])
async def test_share(view, client, raw_client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    msg = str(uuid.uuid4())
    cid, aid = await _create_artifact(
        tmp_path,
        assistant_msg_id="share-review",
        filename="report.md",
        content="# Shared\n\npublic",
        linked_message_ids=[msg],
    )
    await _stub_public_share_messages(monkeypatch, conversation_id=cid, visible_message_ids=[msg])
    token = (await client.post(f"/api/conversations/{cid}/share")).json()["share_token"]
    if view in ("legacy", "predates_file"):
        async with TestSession() as db:
            published = await db.scalar(
                select(ShareLink.created_at).where(ShareLink.share_token == token)
            )
            assert published is not None
            await db.execute(
                update(ShareLink)
                .where(ShareLink.share_token == token)
                .values(
                    artifact_versions=null(),
                    checkpoint_id=null(),
                    snapshot_title=null(),
                    snapshot_at=null(),
                    created_at=published - timedelta(days=1)
                    if view == "predates_file"
                    else published,
                )
            )
            await db.commit()
    public = f"/api/shares/{token}/artifacts/{aid}"
    url = f"/api/artifacts/{aid}"
    b, c = (await seed_conversation_with_agent(), await seed_conversation_with_agent())
    versions = []

    async def check(label):
        r = await raw_client.get(public + "/download")
        t = await raw_client.get(public + "/content")
        items = (await client.get(f"/api/conversations/{b}/artifacts")).json()
        if view == "predates_file":
            assert r.status_code == 404 and t.status_code == 404
            return
        if label == "v1":
            assert r.status_code == 200 and t.status_code == 200
        if view in ("public", "legacy"):
            assert t.status_code == 200 and t.json().get("text") == "# Shared\n\npublic"
            assert r.status_code == 200 and r.content == b"# Shared\n\npublic"
        if view == "card" and label != "v1":
            assert len(items) == 1
            assert (await client.get(items[0]["download_url"])).content.endswith(b"B-only")
        if items:
            versions.append(items[0]["version_number"])
            if view == "card":
                assert versions[-1] == 2

    await check("v1")
    for who, before, after in [(b, "public", "B-only"), (c, "B-only", "C-only")]:
        v = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
        req = {
            "mode": "edit",
            "target_conversation_id": str(who),
            "base_version_id": v,
            "request_id": str(uuid.uuid4()),
            "changes": [{"op": "replace", "before": before, "value": after}],
        }
        r = await client.post(url + "/proposals", json=req)
        assert r.status_code == 202, r.text
        p = r.json()
        r = await client.post(
            url + "/proposals/" + p["proposal_id"] + "/commit",
            json={k: p[k] for k in ["request_id", "base_version_id", "digest"]},
        )
        assert r.status_code == 201, r.text
        await check(after)
