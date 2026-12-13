import hashlib
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import settings
from tests.test_artifacts_router import _create_artifact


@pytest.mark.asyncio
async def test_edit_conflict_replay_copy_restore_and_cancel(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    cid, aid = await _create_artifact(tmp_path)
    url = f"/api/artifacts/{aid}"
    v1 = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    original = (await client.get(url + "/download")).content

    async def stage(mode, base=v1, **params):
        body = {
            "mode": mode,
            "base_version_id": base,
            "target_conversation_id": cid,
            "request_id": str(uuid.uuid4()),
            **params,
        }
        res = await client.post(url + "/proposals", json=body)
        assert res.status_code == 202, res.text
        assert (await client.post(url + "/proposals", json=body)).json() == res.json()
        data = res.json()
        link = url + "/proposals/" + data["proposal_id"]
        assert (await client.get(link)).json() == data
        preview = (await client.get(link + "/preview")).content
        assert hashlib.sha256(preview).hexdigest() == data["digest"]
        return link, {k: data[k] for k in ["request_id", "base_version_id", "digest"]}

    changes = [{"op": "replace", "before": "hello", "value": "revised"}]
    first, body = await stage("edit", changes=changes)
    other, old = await stage("edit", changes=changes)
    assert (
        await client.post(first + "/commit", json={**body, "digest": "a" * 64})
    ).status_code == 409
    saved = await client.post(first + "/commit", json=body)
    assert saved.status_code == 201, saved.text
    replay = await client.post(first + "/commit", json=body)
    assert replay.status_code == 200 and replay.json() == saved.json()
    assert (await client.post(other + "/commit", json=old)).status_code == 409
    assert (await client.delete(other)).status_code == 204
    assert (await client.get(other)).status_code == 410
    assert (await client.get(url + "/download?version_id=" + v1)).content == original
    assert b"revised" in (await client.get(url + "/download")).content
    copy, params = await stage("copy")
    copied = (await client.post(copy + "/commit", json=params)).json()
    assert copied["artifact_id"] != aid and copied["version_number"] == 1
    restore, params = await stage("restore", saved.json()["version_id"], restore_version_id=v1)
    restored = (await client.post(restore + "/commit", json=params)).json()
    assert restored["version_number"] == 3
    assert (await client.get(url + "/download")).content == original
