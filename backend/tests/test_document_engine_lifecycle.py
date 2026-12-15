import asyncio
import sys
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import document_engine as engine


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(engine, "LIMIT", asyncio.Semaphore(1))
    monkeypatch.setattr(engine.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "a" * 64)


@pytest.mark.asyncio
async def test_queued_job_rechecks_engine_before_sending_document(configured, monkeypatch):
    start = AsyncMock(side_effect=AssertionError("A stale request started a worker"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    async with engine.LIMIT:
        task = asyncio.create_task(engine.run("create", "md", "docx", b"input"))
        await asyncio.sleep(0)
        monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "b" * 64)
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_CHANGED"):
        await task
    start.assert_not_called()


@pytest.mark.asyncio
async def test_failure_to_start_worker_is_retryable(configured, monkeypatch):
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("runner down"))
    )
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE") as error:
        await engine.run("create", "md", "docx", b"input")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_cancel_does_not_return_partial_bytes_and_releases_slot(configured, monkeypatch):
    spawn = asyncio.create_subprocess_exec
    started = asyncio.Event()
    workers = []
    names = []

    async def launch(*args, **kw):
        if args[1] == "rm":
            assert args[-1] == names[0]
            names.append(args[-1])
            return await spawn(sys.executable, "-c", "pass", **kw)
        names.append(args[args.index("--name") + 1])
        script = "import sys;sys.stdin.read();print('ok',end='',flush=True)"
        if not workers:
            script += ";import time;time.sleep(60)"
        proc = await spawn(sys.executable, "-c", script, **kw)
        workers.append(proc)
        started.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    task = asyncio.create_task(engine.run("create", "md", "docx", b"input"))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert workers[0].returncode is not None
    assert len(names) == 2
    assert await asyncio.wait_for(engine.run("create", "md", "docx", b"input"), timeout=3) == b"ok"
    assert names[2] != names[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["docx", "hwpx"])
async def test_switch_after_validation_needs_retry_before_first_publication(
    kind, client, monkeypatch, configured, tmp_path
):
    import uuid

    from app.services.artifacts import hangul, office_generation
    from tests.artifact_test_helpers import seed_artifact_conversation

    cid, _ = await seed_artifact_conversation()
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    word = kind == "docx"
    attr = "document_engine_image" if word else "document_hangul_image"
    old, new = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    monkeypatch.setattr(settings, attr, old)
    api = "/api/documents/generate-" + ("office" if word else "hwpx")
    spec = {"paragraphs": ["서울"]}
    body = {
        "title": "출고",
        "target_conversation_id": str(cid),
        "request_id": str(uuid.uuid4()),
        **({"document": {"kind": kind, **spec}} if word else spec),
    }
    builds = []

    async def build(_):
        builds.append(engine.image(kind))
        if len(builds) == 1:
            monkeypatch.setattr(settings, attr, new)
            return b"interrupted"
        return b"verified"

    monkeypatch.setattr(office_generation if word else hangul, "build_document", build)
    stopped = await client.post(api, json=body)
    assert stopped.status_code == 503 and "DOCUMENT_ENGINE_CHANGED" in stopped.text
    monkeypatch.setattr(settings, attr, old)
    retry = await client.post(api, json=body)
    assert retry.status_code == 201 and retry.json()["version_number"] == 1
    monkeypatch.setattr(settings, attr, new)
    replay = await client.post(api, json=body)
    assert replay.status_code == 200 and replay.json() == retry.json()
    assert builds == [old, old]
    url = "/api/artifacts/" + retry.json()["artifact_id"] + "/download"
    assert (await client.get(url)).content == b"verified"


@pytest.mark.asyncio
async def test_skill_discards_new_output_if_engine_switched(configured, monkeypatch, tmp_path):
    from unittest.mock import Mock

    from app.services import verified_skill

    async def build(_):
        monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "b" * 64)
        return b"interrupted"

    monkeypatch.setattr(settings, "document_hangul_image", "sha256:" + "d" * 64)
    monkeypatch.setattr(verified_skill.office_generation, "build_document", build)
    persist = Mock()
    monkeypatch.setattr(verified_skill, "persist", persist)
    draft = '{"title":"출고","document":{"kind":"docx","paragraphs":["서울"]}}'
    result = await verified_skill.publish(tmp_path, "new", draft)
    persist.assert_not_called()
    assert result.startswith("Error")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [125, 126, 127])
async def test_missing_local_image_before_payload_write_is_retryable(configured, monkeypatch, code):
    from unittest.mock import Mock

    writer = Mock(spec=asyncio.StreamWriter)
    writer.is_closing.return_value = True
    writer.write.side_effect = RuntimeError("transport closed")
    proc = Mock(stdin=writer, stdout=asyncio.StreamReader(), returncode=code)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE") as failure:
        await engine.run("create", "md", "docx", b"report")
    assert failure.value.status_code == 503
    writer.write.assert_not_called()


@pytest.mark.asyncio
async def test_pipe_closed_as_payload_is_written_is_retryable(configured, monkeypatch):
    from unittest.mock import Mock

    writer = Mock(spec=asyncio.StreamWriter)
    writer.is_closing.return_value = True
    writer.write.side_effect = RuntimeError("transport closed")
    proc = Mock(stdin=writer, stdout=asyncio.StreamReader(), returncode=1)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_INTERRUPTED") as failure:
        await engine.run("create", "md", "docx", b"report")
    assert failure.value.status_code == 503
