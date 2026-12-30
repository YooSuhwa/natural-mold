from uuid import uuid4

import pytest

from app.config import settings
from tests.test_share_artifacts_router import _create_artifact, _stub_public_share_messages

pytestmark = pytest.mark.usefixtures("share_saver")


@pytest.mark.asyncio
async def test_share_stays_on_published_version(client, raw_client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "store"))
    monkeypatch.setattr(settings, "artifact_revisions", True)
    msg = str(uuid4())
    cid, aid = await _create_artifact(
        tmp_path,
        assistant_msg_id="pin",
        filename="report.md",
        content="before",
        linked_message_ids=[msg],
    )
    await _stub_public_share_messages(monkeypatch, conversation_id=cid, visible_message_ids=[msg])
    share = f"/api/conversations/{cid}/share"
    owner = f"/api/artifacts/{aid}"
    v1 = (await client.get(owner + "/versions")).json()["items"][0]["version_id"]
    token = (await client.post(share)).json()["share_token"]
    root = f"/api/shares/{token}"
    card = root + "/artifacts/" + aid
    req = {
        "mode": "edit",
        "target_conversation_id": cid,
        "request_id": str(uuid4()),
        "base_version_id": v1,
        "changes": [{"op": "replace", "before": "before", "value": "after"}],
    }
    staged = await client.post(owner + "/proposals", json=req)
    assert staged.status_code == 202
    proposal = staged.json()
    confirm = {k: proposal[k] for k in ("base_version_id", "request_id", "digest")}
    commit = owner + "/proposals/" + proposal["proposal_id"] + "/commit"
    saved = await client.post(commit, json=confirm)
    assert saved.status_code == 201
    v2 = saved.json()["version_id"]
    assert (await client.post(commit, json=confirm)).status_code == 200
    assert (await client.post(share)).json()["share_token"] == token
    assert (await client.get(owner + "/download")).content == b"after"
    assert (await raw_client.get(card)).json()["version_id"] == v1
    body = await raw_client.get(card + "/download", params={"version_id": v2})
    assert body.content == b"before"
    urls = [
        root,
        root + "/messages",
        root + "/artifacts",
        card,
        card + "/content",
        card + "/download",
    ]
    for url in urls:
        live = await raw_client.get(url)
        assert live.status_code == 200
        assert live.headers.get_list("cache-control") == ["private, no-store"]
    assert (await client.delete(share)).status_code == 204
    denied = [await raw_client.get(url) for url in urls]
    assert all(r.status_code == 404 for r in denied)
    assert (await client.get(owner + "/download")).content == b"after"
    assert all(r.headers.get_list("cache-control") == ["private, no-store"] for r in denied)
