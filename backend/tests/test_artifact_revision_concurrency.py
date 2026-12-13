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
        proposal = await client.get(link)
        preview = await client.get(link + "/preview")
        for response in (proposal, preview):
            assert response.status_code == 200
            assert response.headers.get_list("cache-control") == ["private, no-store"]
        assert proposal.json() == data
        assert hashlib.sha256(preview.content).hexdigest() == data["digest"]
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
    assert (await client.get(url + "/content?full_text=true&version_id=" + v1)).content == original
    current = await client.get(
        url + "/content?full_text=true&version_id=" + saved.json()["version_id"]
    )
    assert b"revised" in current.content
    copy, params = await stage("copy")
    copied = (await client.post(copy + "/commit", json=params)).json()
    assert copied["artifact_id"] != aid and copied["version_number"] == 1
    copied_url = f"/api/artifacts/{copied['artifact_id']}"
    assert (await client.get(copied_url + "/download")).content == original
    items = (await client.get(f"/api/conversations/{cid}/artifacts")).json()
    names = {item["id"]: item["display_name"] for item in items}
    assert names[copied["artifact_id"]] == names[aid]
    restore, params = await stage("restore", saved.json()["version_id"], restore_version_id=v1)
    restored = (await client.post(restore + "/commit", json=params)).json()
    assert restored["version_number"] == 3
    assert (await client.get(url + "/download")).content == original


@pytest.mark.asyncio
async def test_expired_preview_gc_preserves_active_preview_and_source(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from sqlalchemy import select

    from app.models.conversation_artifact import ArtifactProposal
    from app.services.artifacts import proposals
    from tests.conftest import TestSession

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    cid, aid = await _create_artifact(tmp_path)
    url = f"/api/artifacts/{aid}"
    v1 = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    original = (await client.get(url + "/download")).content
    links = []
    clock = proposals.now()
    for hour in [0, 12]:
        current = clock + timedelta(hours=hour)
        monkeypatch.setattr(proposals, "now", lambda when=current: when)
        res = await client.post(
            url + "/proposals",
            json={
                "request_id": str(uuid.uuid4()),
                "target_conversation_id": cid,
                "mode": "copy",
                "base_version_id": v1,
            },
        )
        assert res.status_code == 202
        links.append(url + "/proposals/" + res.json()["proposal_id"] + "/preview")
    monkeypatch.setattr(proposals, "now", lambda: clock + timedelta(hours=25))
    async with TestSession() as session:
        assert await proposals.expire_previews(session) == 1
        assert await proposals.expire_previews(session) == 0
        remaining = (
            await session.scalars(
                select(ArtifactProposal.preview).where(ArtifactProposal.preview.is_not(None))
            )
        ).all()
        assert remaining == [original]
    assert (await client.get(links[0])).status_code == 410
    assert (await client.get(links[1])).content == original
    assert (await client.get(url + "/download")).content == original


def test_docx_structured_changes_preserve_duplicate_cells_and_reject_template_drift(monkeypatch):
    import io
    from zipfile import ZipFile

    from fastapi import HTTPException

    from app.services.artifacts import docx_revision

    def fixture(first="같은 값", second="같은 값", heading="요약", style="baseline"):
        def line(value):
            return f'<w:p><w:r><w:t xml:space="preserve">{value}</w:t></w:r></w:p>'

        out = io.BytesIO()
        with ZipFile(out, "w") as z:
            z.writestr("docProps/core.xml", "Generated by Moldy DOCX built-in skill")
            z.writestr("word/styles.xml", style)
            z.writestr(
                "word/document.xml",
                line(heading)
                + line("설명")
                + f"<w:tbl><w:tr><w:tc>{line('이름')}</w:tc></w:tr>"
                + f"<w:tr><w:tc>{line(first)}</w:tc></w:tr>"
                + f"<w:tr><w:tc>{line(second)}</w:tc></w:tr></w:tbl>",
            )
        return out.getvalue()

    def render(spec):
        return fixture(spec["table"]["rows"][0][0], spec["table"]["rows"][1][0], spec["title"])

    monkeypatch.setattr(docx_revision, "generate", render)
    original = fixture()
    selection = [("/table/rows/1/0", None, "수정")]
    data, validation = docx_revision.edit_docx(original, selection)
    assert docx_revision.read_spec(data)[0]["table"]["rows"] == [["같은 값"], ["수정"]]
    assert validation["preserved_fields"] == 4
    assert docx_revision.read_spec(original)[1]["/table/rows/1/0"] == "같은 값"
    for changes in [
        [(None, "같은 값", "수정")],
        [("/table/rows/2/0", None, "수정")],
        selection * 2,
    ]:
        with pytest.raises(HTTPException) as raised:
            docx_revision.edit_docx(original, changes)
        assert raised.value.status_code == 422
    with pytest.raises(HTTPException) as mismatch:
        docx_revision.edit_docx(fixture(style="other"), selection)
    assert mismatch.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["retry", "cancel", "expire", "corrupt", "deleted"])
async def test_interrupted_proposal_object(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolution: str
) -> None:
    from datetime import timedelta

    from fastapi import HTTPException

    from app.services.artifacts import proposal_objects, proposals
    from tests.conftest import TestSession

    root = tmp_path / "storage"
    monkeypatch.setattr(settings, "artifact_storage_dir", str(root))
    cid, aid = await _create_artifact(tmp_path)
    url = f"/api/artifacts/{aid}"
    source = (await client.get(url + "/download")).content
    base = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    proposal = (
        await client.post(
            url + "/proposals",
            json={
                "target_conversation_id": cid,
                "mode": "copy",
                "request_id": str(uuid.uuid4()),
                "base_version_id": base,
            },
        )
    ).json()
    link = url + "/proposals/" + proposal["proposal_id"]
    confirm = {k: proposal[k] for k in ("request_id", "base_version_id", "digest")}
    original = proposal_objects.persist_preview
    written = []

    async def interrupt(*args):
        stored = await original(*args)
        written.append(stored.path)
        raise HTTPException(503, "interrupted after object creation")

    with monkeypatch.context() as scoped:
        scoped.setattr(proposal_objects, "persist_preview", interrupt)
        assert (await client.post(link + "/commit", json=confirm)).status_code == 503
    path = written[0]
    assert path.read_bytes() == source
    if resolution == "deleted":
        from sqlalchemy import select

        from app.models.conversation_artifact import ArtifactProposal

        assert (await client.delete(f"/api/conversations/{cid}/artifacts/{aid}")).status_code == 204
        assert (await client.get(url + "/download")).status_code == 404
        unlink = Path.unlink

        def fail_reserved(target, *args, **kwargs):
            if target == path:
                raise OSError("storage busy")
            return unlink(target, *args, **kwargs)

        async with TestSession() as session:
            with monkeypatch.context() as fault:
                fault.setattr(Path, "unlink", fail_reserved)
                with pytest.raises(OSError, match="storage busy"):
                    await proposals.expire_previews(session)
                await session.rollback()
            assert path.exists()
            assert await proposals.expire_previews(session) == 1
            assert await proposals.expire_previews(session) == 0
            assert (await session.scalars(select(ArtifactProposal.preview))).all() == [None]
        assert not path.exists()
        assert [p.read_bytes() for p in root.rglob("*") if p.is_file()] == [source]
        return
    if resolution == "retry":
        result = await client.post(link + "/commit", json=confirm)
        assert result.status_code == 201, result.text
        assert (await client.post(link + "/commit", json=confirm)).status_code == 200
        assert len(list(root.rglob("report.md"))) == 2
        assert (await client.delete(link)).status_code == 409
        assert path.read_bytes() == source
    else:
        if resolution == "expire":
            later = proposals.now() + timedelta(days=2)
            monkeypatch.setattr(proposals, "now", lambda: later)
            async with TestSession() as session:
                assert await proposals.expire_previews(session) == 1
        else:
            if resolution == "corrupt":
                path.write_bytes(b"partial")
                assert (await client.post(link + "/commit", json=confirm)).status_code == 409
                assert path.read_bytes() == b"partial"
            assert (await client.delete(link)).status_code == 204
        assert not path.exists()
        assert (await client.get(link)).status_code == 410
    assert (await client.get(url + "/download")).content == source


@pytest.mark.asyncio
async def test_saved_card_survives_lost_response_in_another_private_chat(
    client, tmp_path, monkeypatch
):
    from fastapi import HTTPException

    from app.services.artifacts import proposals
    from tests.integration._seed import seed_conversation_with_agent

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    cid, aid = await _create_artifact(tmp_path)
    dest = await seed_conversation_with_agent()
    url = f"/api/artifacts/{aid}"
    listing = f"/api/conversations/{dest}/artifacts"
    base = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    body = {
        "mode": "edit",
        "base_version_id": base,
        "target_conversation_id": str(dest),
        "request_id": str(uuid.uuid4()),
        "changes": [{"op": "replace", "before": "hello", "value": "revision"}],
    }
    stage = await client.post(url + "/proposals", json=body)
    assert stage.status_code == 202
    assert (await client.get(listing)).json() == []
    data = stage.json()
    path = url + "/proposals/" + data["proposal_id"]
    confirm = {k: data[k] for k in ("request_id", "base_version_id", "digest")}
    save = proposals.confirm

    async def disconnect(*args, **kwargs):
        result, created = await save(*args, **kwargs)
        assert created and result["version_number"] == 2
        raise HTTPException(503, "response interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(proposals, "confirm", disconnect)
        assert (await client.post(path + "/commit", json=confirm)).status_code == 503
    result = (await client.get(path)).json()["result"]
    for _ in range(2):
        [card] = (await client.get(listing)).json()
        assert card["id"] == aid and card["version_id"] == result["version_id"]
        assert card["conversation_id"] == cid
        assert (
            hashlib.sha256((await client.get(card["download_url"])).content).hexdigest()
            == result["sha256"]
        )
        replay = await client.post(path + "/commit", json=confirm)
        assert replay.status_code == 200 and replay.json() == result
    assert len((await client.get(url + "/versions")).json()["items"]) == 2
    assert (await client.delete(f"/api/conversations/{cid}/artifacts/{aid}")).status_code == 204
    assert (await client.get(listing)).json() == []
