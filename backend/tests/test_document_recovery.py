import asyncio
import hashlib
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from app.models.conversation_run import ConversationRun
from app.services import document_jobs
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_attachment_inputs import _pdf, _seed_run
from tests.test_document_jobs import office


async def worker(monkeypatch):
    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    monkeypatch.setattr(document_jobs, "tenant_sessions", lambda _context: TestSession)
    return document_jobs.DocumentJobs(unit_context(TEST_USER_ID), cid, rid)


@pytest.mark.asyncio
async def test_mixed_batch_preserves_good_result_and_retries_only_the_failure(
    monkeypatch, db, tmp_path
):
    jobs = await worker(monkeypatch)
    parser = AsyncMock(
        side_effect=[
            ("good", 0),
            TimeoutError(),
            TimeoutError(),
            OSError(),
            OSError(),
            ("recovered", 0),
        ]
    )
    monkeypatch.setattr(document_jobs, "parse_document", parser)

    async def read(key, data):
        path = tmp_path / key
        await asyncio.to_thread(path.write_bytes, data)
        return await jobs.read(
            key, path, key + ".docx", "application/zip", hashlib.sha256(data).hexdigest()
        )

    assert await read("valid", office("docx")) == "good"
    for key, data in (
        ("broken", b"bad"),
        ("mismatch", office("xlsx")),
        ("timeout", office("docx")),
        ("interrupt", office("docx")),
    ):
        with pytest.raises((ValueError, OSError)):
            await read(key, data)
    for key, data in (
        ("encrypted", _pdf("private", password="locked")),
        ("corrupt", b"%PDF-invalid"),
    ):
        path = tmp_path / key
        await asyncio.to_thread(path.write_bytes, data)
        assert await jobs.recognize(key, path, hashlib.sha256(data).hexdigest()) == {}
    assert await read("timeout", office("docx")) == "recovered"
    assert parser.await_count == 6
    async with TestSession() as session:
        run = await session.get(ConversationRun, jobs.run_id)
        assert run and run.metadata_json
        states = run.metadata_json["document_jobs"]
        assert states["valid"]["attempt"] == 1 and states["valid"]["status"] == "ready"
        assert states["timeout"]["status"] == "ready" and states["timeout"]["attempt"] == 3
        for key in ("broken", "mismatch", "interrupt", "encrypted", "corrupt"):
            assert states[key]["status"] == "failed" and states[key]["retryable"]


@pytest.mark.asyncio
async def test_cancel_one_waiter_does_not_commit_late_result_or_cancel_peer(monkeypatch, db):
    a, b = await worker(monkeypatch), await worker(monkeypatch)
    waiting = asyncio.Event()
    first_done, second_done = asyncio.Event(), asyncio.Event()
    phases = iter((first_done, second_done))

    async def parse(*args):
        waiting.set()
        await next(phases).wait()
        return ("shared source", 0)

    monkeypatch.setattr(document_jobs, "parse_document", parse)
    model = AsyncMock()

    async def run(job):
        result = await job.consume("same", b"shared", ".docx")
        await model(job.run_id, result)

    first = asyncio.create_task(run(a))
    await asyncio.wait_for(waiting.wait(), 5)
    waiting.clear()
    second = asyncio.create_task(run(b))
    await asyncio.wait_for(waiting.wait(), 5)
    async with TestSession() as session:
        row = await session.get(ConversationRun, a.run_id)
        assert row
        row.cancel_requested_at = datetime.now(UTC)
        await session.commit()
    first_done.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    second_done.set()
    await second
    model.assert_awaited_once_with(b.run_id, ("shared source", 0))
    async with TestSession() as session:
        for job, status in ((a, "canceled"), (b, "ready")):
            row = await session.get(ConversationRun, job.run_id)
            assert row and row.metadata_json
            assert row.metadata_json["document_jobs"]["same"]["status"] == status


@pytest.mark.asyncio
async def test_strict_input_guard_sees_the_expanded_document(tmp_path):
    import uuid

    from langchain_core.messages import AIMessage

    from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware, AttachmentInputs
    from app.agent_runtime.runtime_agent_builder import build_agent
    from app.guardrails.middleware import Guard
    from app.guardrails.rules import BUILTIN_TEMPLATES
    from tests.test_attachment_inputs import _file, _human, _ref
    from tests.test_guardrail_input import ATTACK
    from tests.test_guardrail_middleware import _model

    file = _file(tmp_path, "input.txt", "text/plain", ATTACK.encode())
    files = {file.id: file}
    inputs = AttachmentInputs(files, False, load=AsyncMock(return_value=files), receipt=AsyncMock())
    model = _model(AIMessage(content="unexpected"))
    middleware = AttachmentInputMiddleware(inputs, context_window=64000)
    agent = build_agent(
        model,
        [],
        "Review documents.",
        middleware=[middleware],
        guard=Guard(BUILTIN_TEMPLATES["kr-strict"], uuid.uuid4()),
    )
    message = _human("문서를 요약해 줘", [{**_ref(file, "text"), "document_kind": "file"}])
    result = await agent.ainvoke({"messages": [message]})
    assert not model.seen
    assert "kr-strict" in str(result["messages"][-1].content)


@pytest.mark.asyncio
async def test_post_extraction_revocation_discards_cache_and_blocks_next_call(tmp_path):
    from langchain.agents.middleware import ModelRequest

    from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware, AttachmentInputs
    from app.services.chat_resource_context_errors import ResourceContextNotFoundError
    from tests.test_attachment_inputs import _file, _human, _ref
    from tests.test_guardrail_middleware import _model

    file = _file(tmp_path, "input.docx", document_jobs.DOCUMENT_MIMES["docx"], b"source")
    files = {file.id: file}
    read = AsyncMock(side_effect=[files, ResourceContextNotFoundError()])
    inputs = AttachmentInputs(
        files,
        False,
        load=read,
        receipt=AsyncMock(),
        parse=AsyncMock(return_value="private snippet"),
    )
    middleware = AttachmentInputMiddleware(inputs, context_window=64000)
    message = _human("문서를 요약해 줘", [{**_ref(file, "document"), "document_kind": "artifact"}])
    request = ModelRequest(model=_model(), messages=[message], system_message=None)
    model = AsyncMock()
    with pytest.raises(ResourceContextNotFoundError):
        await middleware.awrap_model_call(request, model)
    model.assert_not_awaited()
    assert not middleware._blocks and not middleware._documents.documents
    assert not middleware._files
