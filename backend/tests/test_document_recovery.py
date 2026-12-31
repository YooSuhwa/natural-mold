import asyncio
import hashlib
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime import document_tools
from app.agent_runtime.attachment_contract import AttachmentFile
from app.models.conversation_run import ConversationRun
from app.services import document_jobs
from app.services.document_cache import ParseCache
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_attachment_inputs import _pdf, _seed_run
from tests.test_document_jobs import office


async def worker(monkeypatch):
    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    monkeypatch.setattr(document_jobs, "tenant_sessions", lambda _context: TestSession)
    monkeypatch.setattr(document_jobs, "cache", ParseCache())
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
    monkeypatch.setattr(document_jobs, "worker_available", lambda: False)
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
@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_cancel_one_waiter_does_not_commit_late_result_or_cancel_peer(monkeypatch):
    a, b = await worker(monkeypatch), await worker(monkeypatch)
    waiting = asyncio.Event()
    first_done = asyncio.Event()

    async def parse(*args):
        waiting.set()
        await first_done.wait()
        return ("shared source", 0)

    parser = AsyncMock(side_effect=parse)
    monkeypatch.setattr(document_jobs, "parse_document", parser)
    model = AsyncMock()

    async def run(job):
        result = await job.consume("same", b"shared", ".docx")
        await model(job.run_id, result)

    first = asyncio.create_task(run(a))
    await asyncio.wait_for(waiting.wait(), 5)
    joined = asyncio.Event()
    read = document_jobs.cache.read

    async def observe_join(*args):
        joined.set()
        return await read(*args)

    monkeypatch.setattr(document_jobs.cache, "read", observe_join)
    second = asyncio.create_task(run(b))
    await asyncio.wait_for(joined.wait(), 5)
    assert any(work.waiters == 2 for work in document_jobs.cache.pending.values())
    async with TestSession() as session:
        row = await session.get(ConversationRun, a.run_id)
        assert row
        row.cancel_requested_at = datetime.now(UTC)
        await session.commit()
    first_done.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await second
    parser.assert_awaited_once()
    assert await b.consume("same", b"shared", ".docx") == ("shared source", 0)
    parser.assert_awaited_once()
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


@pytest.mark.asyncio
async def test_rollout_stops_new_writes_but_retains_reads_and_cancel(client, tmp_path, monkeypatch):
    import uuid

    from app.config import settings
    from tests.test_artifacts_router import _create_artifact

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    cid, aid = await _create_artifact(tmp_path)
    url = f"/api/artifacts/{aid}"
    version = (await client.get(url + "/versions")).json()["items"][0]["version_id"]
    request = {
        "mode": "edit",
        "target_conversation_id": cid,
        "base_version_id": version,
        "request_id": str(uuid.uuid4()),
        "changes": [{"op": "replace", "before": "hello", "value": "changed"}],
    }
    pending = (await client.post(url + "/proposals", json=request)).json()
    endpoint = url + "/proposals/" + pending["proposal_id"]
    monkeypatch.setattr(settings, "artifact_revisions", False)
    body = {key: pending[key] for key in ("request_id", "base_version_id", "digest")}
    assert (await client.post(endpoint + "/commit", json=body)).status_code == 503
    request["request_id"] = str(uuid.uuid4())
    assert (await client.post(url + "/proposals", json=request)).status_code == 503
    assert (await client.get(url + "/download")).content.endswith(b"hello")
    assert (await client.delete(endpoint)).status_code == 204
    monkeypatch.setattr(settings, "document_parse_formats", "hwpx,pptx")
    assert set(document_jobs.enabled_formats()) == {"hwpx", "pptx"}
    monkeypatch.setattr(settings, "document_range_tools", False)
    from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware, AttachmentInputs

    inputs = AttachmentInputs({}, False, load=AsyncMock(), receipt=AsyncMock())
    assert not AttachmentInputMiddleware(inputs).tools


@pytest.mark.asyncio
async def test_message_evidence_is_not_overwritten_by_a_later_answer(monkeypatch):
    import uuid

    from langchain_core.messages import AIMessage

    from app.agent_runtime.document_tools import verify_citations
    from app.models.message_event import MessageEvent
    from app.services.documents import message_evidence

    jobs = await worker(monkeypatch)
    ids = [uuid.uuid4(), uuid.uuid4()]
    async with TestSession() as db:
        db.add(
            MessageEvent(
                conversation_id=jobs.conversation_id,
                assistant_msg_id=str(jobs.run_id),
                linked_message_ids=list(map(str, ids)),
                events=[],
            )
        )
        await db.commit()
    for mid, reason in zip(ids, ["budget", "vision"], strict=True):
        evidence = [{"ref": {"id": "key"}, "omitted_reason": reason}]
        verify_citations(AIMessage(id=str(mid), content="ok"), evidence)
        await jobs.receipt(evidence)
    async with TestSession() as db:
        for mid, reason in zip(ids, ["budget", "vision"], strict=True):
            response = await message_evidence(db, jobs.context, jobs.conversation_id, mid)
            assert response["items"][0]["omitted_reason"] == reason


async def test_an_answer_that_only_cites_what_is_not_there_is_marked(monkeypatch):
    from app.models.message_event import MessageEvent
    from app.services.documents import message_evidence

    jobs = await worker(monkeypatch)
    wrong, right = uuid.uuid4(), uuid.uuid4()
    async with TestSession() as db:
        db.add(
            MessageEvent(
                conversation_id=jobs.conversation_id,
                assistant_msg_id=str(jobs.run_id),
                linked_message_ids=[str(wrong), str(right)],
                events=[],
            )
        )
        await db.commit()

    async def seen(ident: uuid.UUID) -> tuple[int, bool]:
        async with TestSession() as db:
            found = await message_evidence(db, jobs.context, jobs.conversation_id, ident)
        return len(found["items"]), found["unverified_citation"]

    await jobs.receipt([{"response_id": str(wrong), "unverified_citation": True}])
    assert await seen(jobs.run_id) == await seen(wrong) == (0, True)
    source = {"ref": {"id": "key"}, "omitted_reason": "budget"}
    await jobs.receipt([{**source, "response_id": str(right)}])
    assert await seen(jobs.run_id) == await seen(right) == (1, False)
    assert await seen(wrong) == (0, True)


@pytest.mark.asyncio
async def test_empty_pdf_cannot_be_ready(monkeypatch, tmp_path):
    jobs = await worker(monkeypatch)
    path = tmp_path / "blank.pdf"
    data = _pdf("")
    await asyncio.to_thread(path.write_bytes, data)
    assert await jobs.recognize("blank", path, hashlib.sha256(data).hexdigest()) == {}
    async with TestSession() as session:
        run = await session.get(ConversationRun, jobs.run_id)
        assert run and run.metadata_json
        assert run.metadata_json["document_jobs"]["blank"]["status"] == "failed"


@pytest.mark.asyncio
async def test_successful_reselection_clears_only_delivered_files(monkeypatch, db):
    from app.services.chat.document_inputs import previous_documents

    jobs = await worker(monkeypatch)
    refs = [
        {"id": name, "form": form}
        for name, form in (("text", "text"), ("pic", "image"), ("skipped", "image"))
    ]
    run = await db.get(ConversationRun, jobs.run_id)
    assert run
    run.status = "failed"
    run.is_active = False
    manifest = {"items": refs}
    run.metadata_json = {
        "attachment_inputs": manifest,
        "document_hold": {r["id"]: {} for r in refs},
    }
    await db.commit()
    repeated = await _seed_run(jobs.conversation_id, supports_vision=True)
    retry = await db.get(ConversationRun, repeated)
    assert retry
    retry.metadata_json = {
        "attachment_inputs": manifest,
        "document_evidence": [
            {"ref": refs[0]},
            {"ref": refs[1]},
            {"ref": refs[2], "omitted_reason": "budget"},
        ],
    }
    await db.commit()
    failed = set()
    await previous_documents(db, unit_context(TEST_USER_ID), jobs.conversation_id, failed=failed)
    assert failed == {"skipped"}


def _source(page: int, **more: object) -> dict:
    return {"ref": {"id": "book"}, "page": page, "selection": None, "partial": False, **more}


async def test_the_newest_sources_of_an_answer_are_kept(monkeypatch):
    jobs = await worker(monkeypatch)
    await jobs.receipt([_source(page) for page in range(1, 91)])
    left = {"omitted_reason": "budget"}
    newest = [*(_source(page) for page in range(91, 121)), _source(90, cited=True)]
    await jobs.receipt([*newest, _source(1, **left)])
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, jobs.run_id)
        saved = {item["page"]: item for item in (run.metadata_json or {})["document_evidence"]}
    assert set(range(90, 121)) <= saved.keys() and len(saved) == 100
    assert saved[90]["cited"] and not saved[1].get("omitted_reason")


async def test_a_lookup_is_repeated_for_the_same_person_without_new_work(monkeypatch, tmp_path):
    jobs = await worker(monkeypatch)
    monkeypatch.setattr(document_jobs, "lookups", ParseCache())
    parser = AsyncMock(side_effect=[TimeoutError(), *((f"image-{n}", 0) for n in range(8))])
    monkeypatch.setattr(document_jobs, "parse_document", parser)
    read: list[str] = []
    monkeypatch.setattr(document_tools, "sheet_range", lambda *args: read.append(args[2]) or "C")
    file = AttachmentFile(
        "slides",
        "slides.pptx",
        document_jobs.DOCUMENT_MIMES["pptx"],
        tmp_path / "slides",
        hashlib.sha256(office("pptx")).hexdigest(),
    )
    await asyncio.to_thread(file.path.write_bytes, office("pptx"))
    with pytest.raises(TimeoutError):
        await jobs.render(b"pdf", 1)
    looks = [
        lambda jobs: jobs.render(b"pdf", 1),
        lambda jobs: jobs.render(b"pdf", 2),
        lambda jobs: jobs.render(b"other", 1),
        lambda jobs: jobs.figure(file, 1),
        lambda jobs: jobs.figure(file, 1, 2),
    ]
    for _ in range(2):
        assert [await look(jobs) for look in looks] == [f"image-{n}" for n in range(5)]
        for sheet, address in (("1월", "A1:B2"), ("1월", "A3:B4"), ("2월", "A1:B2")):
            assert await jobs.sheet(file, sheet, address) == "C"
    assert read == ["A1:B2", "A3:B4", "A1:B2"]
    someone_else = document_jobs.DocumentJobs(
        unit_context(uuid.uuid4()), jobs.conversation_id, jobs.run_id
    )
    assert await someone_else.render(b"pdf", 1) == "image-5"
    assert await someone_else.figure(file, 1) == "image-6"
    await someone_else.sheet(file, "1월", "A1:B2")
    unpinned = replace(file, digest=None)
    for _ in range(2):
        await jobs.sheet(unpinned, "1월", "A1:B2")
    assert len(read) == 6 and parser.await_count == 8
