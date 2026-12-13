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
