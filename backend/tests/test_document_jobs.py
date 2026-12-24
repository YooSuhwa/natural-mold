from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.services.document_jobs import DOCUMENT_MIMES, PARTS, document_mime


def office(kind: str, extra: str = "") -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as output:
        output.writestr(
            "[Content_Types].xml",
            '<Types><Default Extension="bin" ContentType="binary.macroEnabled.main"/></Types>',
        )
        output.writestr(PARTS[kind], "<xml/>")
        if extra:
            output.writestr(extra, "bad")
    return data.getvalue()


@pytest.mark.parametrize("ext", list(PARTS))
def test_generic_mime_requires_matching_container(ext: str) -> None:
    assert document_mime(f"a.{ext}", "application/octet-stream", office(ext)) == DOCUMENT_MIMES[ext]
    for data in (
        b"invalid",
        office(ext, "../outside"),
        office(ext, "vbaProject.bin"),
        office(ext, "inside.zip"),
    ):
        with pytest.raises(ValueError, match="invalid document"):
            document_mime(f"a.{ext}", "application/octet-stream", data)


def test_reject_swapped_formats() -> None:
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.docx", "application/zip", office("xlsx"))
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.docx", "text/plain", office("docx"))
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("bad.hwp", "application/x-hwp", b"invalid")


@pytest.mark.asyncio
async def test_document_tools_only_expand_an_authorized_alias(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage, ToolMessage

    from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputs
    from app.agent_runtime.document_tools import DocumentTools
    from tests.test_attachment_inputs import _pdf

    file = AttachmentFile("original", "test.pdf", "application/pdf", tmp_path / "test.pdf")
    await asyncio.to_thread(file.path.write_bytes, _pdf("first", "", "last"))
    valid = True

    async def load(ids):
        return {file.id: file} if valid and file.id in ids else {}

    tools = DocumentTools(AttachmentInputs({}, False, load=load))
    read = tools.tools()[1]
    alias = tools.alias(file.id)
    args = {"alias": alias, "first": 3, "last": 3}
    denied = await read.ainvoke({**args, "alias": "../file.pdf"})
    assert "unavailable" in denied and not tools.handles
    with pytest.raises(ValueError, match="Unknown document"):
        await tools.file("../file.pdf")
    handle = await read.ainvoke(args)
    assert "last" not in handle
    request = SimpleNamespace(
        messages=[HumanMessage("question"), ToolMessage(content=handle, tool_call_id="read")]
    )
    expanded = list(request.messages)
    await tools.fit(request, expanded, {file.id: file}, 16000)
    assert expanded[1].content == "Cite [doc1:p3] when used.\n[3쪽] last"
    assert request.messages[1].content == handle
    valid = False
    with pytest.raises(ValueError, match="Document unavailable"):
        await tools.fit(request, expanded, {file.id: file}, 16000)


def test_mixed_pdf_skips_native_text_and_blank_pages(tmp_path):
    from PIL import Image
    from pypdf import PdfReader, PdfWriter

    from app.agent_runtime.attachment_inputs import _read_pdf
    from app.agent_runtime.document_tools import pdf_range
    from app.services.document_jobs import scan_pages
    from tests.test_attachment_inputs import _pdf

    bitmap = BytesIO()
    Image.new("RGB", (100, 100), "gray").save(bitmap, "PDF")
    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(_pdf("native", ""))))
    writer.append(PdfReader(bitmap))
    path = tmp_path / "mixed.pdf"
    writer.write(path)
    assert scan_pages(path.read_bytes()) == [3]
    for _ in range(97):
        writer.add_blank_page(width=100, height=100)
    writer.append(PdfReader(bitmap))
    long = BytesIO()
    writer.write(long)
    assert scan_pages(long.getvalue()) == [3, 101]
    scans = {3: "금액 1,234원"}
    text, _ = _read_pdf(path, scans)
    assert "native" in text and "[2쪽]" not in text
    assert "[3쪽] [OCR" in text and "금액 1,234원" in text
    assert pdf_range(path, 3, 3, scans) in text


@pytest.mark.asyncio
async def test_missing_ocr_model_does_not_fabricate_text(tmp_path, monkeypatch):
    import hashlib
    import uuid
    from unittest.mock import AsyncMock

    from app.services import document_jobs

    data = b"sample"
    path = tmp_path / "test.pdf"
    path.write_bytes(data)
    monkeypatch.setattr(document_jobs, "worker_available", lambda: True)
    native = AsyncMock(return_value=('{"native":{},"scans":[3]}', 0))
    monkeypatch.setattr(document_jobs, "parse_document", native)
    monkeypatch.setattr(document_jobs, "ocr_available", lambda: False)
    jobs = document_jobs.DocumentJobs(AsyncMock(), uuid.uuid4(), uuid.uuid4())
    record = AsyncMock()
    monkeypatch.setattr(jobs, "record", record)
    assert await jobs.recognize("id", path, hashlib.sha256(data).hexdigest()) == {
        3: "OCR unavailable"
    }
    record.assert_awaited_with("id", "ocr_unavailable", 1)
    native.assert_awaited_once_with(data, ".pdf", None)
    monkeypatch.setattr(document_jobs, "ocr_available", lambda: True)
    monkeypatch.setattr(
        document_jobs, "parse_document", AsyncMock(side_effect=document_jobs.OcrUnavailableError)
    )
    assert await jobs.recognize("id", path, hashlib.sha256(data).hexdigest()) == {
        3: "OCR unavailable"
    }
    assert record.await_args is not None
    assert record.await_args.args == ("id", "ocr_unavailable", 1)
    data = b"long"
    path.write_bytes(data)
    parser = AsyncMock()
    monkeypatch.setattr(document_jobs, "parse_document", parser)
    parser.side_effect = [
        ('{"native":{},"scans":[1,2,3,4,5,6,7,8,101]}', 0),
        ("{}", 0),
        ('{"101":"last","1":"first"}', 0),
    ]
    failed = await jobs.recognize("id", path, hashlib.sha256(data).hexdigest())
    assert failed[1] == "OCR failed" and failed[101] == "OCR limit reached"
    parser.reset_mock()
    scans = await jobs.recognize("id", path, hashlib.sha256(data).hexdigest(), 101)
    parser.assert_awaited_once_with(data, ".pdf", [101, *range(1, 8)])
    assert scans[101] == "last" and scans[8] == "OCR limit reached" and scans[1] == "first"
    with pytest.raises(ValueError, match="changed"):
        await jobs.recognize("id", path, "bad")


@pytest.mark.asyncio
async def test_vision_page_is_expanded_only_for_the_authorized_model(monkeypatch, tmp_path):
    import asyncio
    import hashlib
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from langchain_core.messages import ToolMessage

    from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputs
    from app.agent_runtime.document_tools import DocumentTools
    from app.services import document_jobs
    from tests.test_attachment_inputs import _human, _pdf, _ref

    data = _pdf("page one", "page two")
    path = tmp_path / "source.pdf"
    await asyncio.to_thread(path.write_bytes, data)
    file = AttachmentFile(
        "original", "test.pdf", "application/pdf", path, hashlib.sha256(data).hexdigest()
    )

    async def load(ids):
        return {file.id: file} if file.id in ids else {}

    import base64

    from tests.test_attachment_inputs import _png

    encoded = base64.b64encode(_png()).decode()
    parser = AsyncMock(return_value=(encoded, 0))
    monkeypatch.setattr(document_jobs, "parse_document", parser)
    tools = DocumentTools(
        AttachmentInputs({}, True, load=load, render=document_jobs.render_pdf_page)
    )
    render = next(t for t in tools.tools() if t.name == "render_page")
    assert not any(
        t.name == "render_page"
        for t in DocumentTools(AttachmentInputs({}, False, load=load)).tools()
    )
    alias = tools.alias(file.id)
    handle = await render.ainvoke({"alias": alias, "page": 2})
    parser.assert_awaited_once_with(data, ".preview", [2])
    prompt = _human("question", [_ref(file, "pdf")])
    request = SimpleNamespace(messages=[prompt, ToolMessage(content=handle, tool_call_id="render")])
    expanded = [
        prompt.model_copy(update={"content": [{"type": "text", "text": "[omitted]"}]}),
        request.messages[1],
    ]
    receipts = await tools.fit(request, expanded, {file.id: file}, 16000)
    assert expanded[1].content[0]["base64"] == encoded
    assert receipts[0]["page"] == 2
    assert request.messages[1].content == handle
    assert not await tools.fit(request, expanded, {}, 16000)
    assert encoded not in str(expanded)


@pytest.mark.asyncio
async def test_job_reclaims_expired_attempt_and_discards_old_results(monkeypatch, db):
    import asyncio
    from unittest.mock import AsyncMock

    from app.models.conversation_run import ConversationRun
    from app.services import document_jobs
    from app.services.document_cache import ParseCache
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.integration._seed import seed_conversation_with_agent
    from tests.test_attachment_inputs import _seed_run

    cid = await seed_conversation_with_agent()
    rid = await _seed_run(cid, supports_vision=False)
    monkeypatch.setattr(document_jobs, "tenant_sessions", lambda _context: TestSession)
    jobs = document_jobs.DocumentJobs(unit_context(TEST_USER_ID), cid, rid)
    await jobs.record("pdf", "queued")
    original = await jobs.record("pdf", "ocr")
    assert original and original.attempt == 1
    assert not await jobs.record("pdf", "ocr")
    await jobs.record("pdf", "ocr", lease=original)
    async with TestSession() as session:
        run = await session.get(ConversationRun, rid)
        assert run and run.metadata_json
        job = run.metadata_json["document_jobs"]["pdf"]
        run.metadata_json = {
            **run.metadata_json,
            "document_jobs": {"pdf": {**job, "lease_until": 0}},
        }
        await session.commit()
    await jobs.record("pdf", "queued")
    current = await jobs.record("pdf", "ocr")
    assert current and current.attempt == 2
    with pytest.raises(asyncio.CancelledError):
        await jobs.record("pdf", "ocr_ready", lease=original)
    await jobs.record("pdf", "ocr_ready", lease=current)
    parser = AsyncMock(side_effect=[TimeoutError(), ("recovered", 0)])
    monkeypatch.setattr(document_jobs, "parse_document", parser)
    monkeypatch.setattr(document_jobs, "cache", ParseCache())
    assert await jobs.consume("other", b"data", ".docx") == ("recovered", 0)
    async with TestSession() as session:
        run = await session.get(ConversationRun, rid)
        assert run and run.metadata_json
        assert run.metadata_json["document_jobs"]["other"]["attempt"] == 2
        assert run.metadata_json["document_jobs"]["other"]["status"] == "ready"


@pytest.mark.asyncio
async def test_pdf_body_is_sent_once_for_two_ids_and_repeated_page_reads(tmp_path):
    import asyncio
    import hashlib
    from types import SimpleNamespace

    from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

    from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputs
    from app.agent_runtime.document_tools import DocumentTools
    from tests.test_attachment_inputs import _pdf

    data = _pdf("first", "", "LAST-ONLY")
    files = {}
    for key in ("direct", "previous"):
        path = tmp_path / key
        await asyncio.to_thread(path.write_bytes, data)
        files[key] = AttachmentFile(
            key, "same.pdf", "application/pdf", path, hashlib.sha256(data).hexdigest()
        )

    async def load(ids):
        return {key: files[key] for key in ids}

    tools = DocumentTools(AttachmentInputs(files, False, load=load))
    human = HumanMessage(
        "3쪽",
        additional_kwargs={"moldy_attachments": [{"id": key, "form": "pdf"} for key in files]},
    )
    raw = human.model_copy(
        update={
            "content": [{"type": "text", "text": "3쪽"}]
            + [{"type": "text", "text": "file\n```\ntext"} for _ in files]
        }
    )
    for repeat in (False, True):
        request = SimpleNamespace(messages=[human])
        expanded: list[BaseMessage] = [raw]
        if repeat:
            for key in files:
                handle = await tools.tools()[1].ainvoke(
                    {"alias": tools.alias(key), "first": 3, "last": 3}
                )
                msg = ToolMessage(content=handle, tool_call_id=key)
                request.messages.append(msg)
                expanded.append(msg)
        receipts = await tools.fit(request, expanded, files, 8192)
        assert len(receipts) == 1 and receipts[0]["page"] == 3
        assert str([m.content for m in expanded]).count("LAST-ONLY") == 1


@pytest.mark.asyncio
async def test_budget_omission_cannot_create_citation(tmp_path, db):
    import uuid
    from types import SimpleNamespace

    from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputs
    from app.agent_runtime.document_tools import DocumentTools
    from app.models.conversation_run import ConversationRun
    from app.services.chat.document_inputs import evidence_for_run
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.test_attachment_inputs import _human, _ref

    file = AttachmentFile(str(uuid.uuid4()), "a.txt", "text/plain", tmp_path / "a.txt")
    tools = DocumentTools(AttachmentInputs({}, False))
    human = _human("질문", [_ref(file, "text")])
    expanded = [
        human.model_copy(update={"content": [{"type": "text", "text": "file\n```\nSECRET"}]})
    ]
    receipts = await tools.fit(SimpleNamespace(messages=[human]), expanded, {file.id: file}, 512)
    assert "SECRET" not in str(expanded)
    assert receipts[0]["omitted_reason"] == "budget"
    run = ConversationRun(
        id=uuid.uuid4(),
        metadata_json={"document_evidence": [{**receipts[0], "citation_id": "forged"}]},
    )
    [item] = await evidence_for_run(db, unit_context(TEST_USER_ID), run)
    assert set(item) == {"citation_id", "omitted_reason"}
    assert item["citation_id"] != "forged"
    assert item["omitted_reason"] == "budget"


def test_answer_citations_require_the_exact_delivered_page_or_range():
    from langchain_core.messages import AIMessage

    from app.agent_runtime.document_tools import verify_citations

    evidence = [
        {"alias": "doc1", "page": 3},
        {"alias": "doc2", "selection": "Second!A2:A121"},
        {"alias": "doc3", "omitted_reason": "budget"},
    ]
    verify_citations(AIMessage(content="결과 [doc1:p3] [doc2:Second!A2:A121]"), evidence)
    assert evidence[0]["cited"] and evidence[1]["cited"]
    assert not any(x.get("unverified_citation") for x in evidence)
    verify_citations(AIMessage(content="잘못된 위치 [doc1:p7] [doc2:A1] [doc3] [doc99]"), evidence)
    assert not any(x.get("cited") for x in evidence)
    assert evidence[0]["unverified_citation"]


def test_additional_formats_require_real_containers():
    data = b'<?xml version="1.0"?><HWPML><BODY/></HWPML>'
    assert document_mime("a.hml", "text/xml", data) == "application/x-hwpml"
    for ext in ("odt", "ppt", "xls", "hml"):
        with pytest.raises(ValueError, match="invalid document"):
            document_mime("wrong." + ext, "application/octet-stream", office("docx"))
    with pytest.raises(ValueError, match="invalid document"):
        document_mime("renamed.hml", "text/xml", data.replace(b"HWPML", b"other"))


def test_local_ocr_honors_disabled_flag_with_models_present(tmp_path, monkeypatch):
    from app.services import document_jobs

    monkeypatch.setattr(document_jobs, "worker_available", lambda: True)
    monkeypatch.setattr(document_jobs, "ROOT", tmp_path)
    monkeypatch.setattr(document_jobs.settings, "document_worker_socket", "")
    monkeypatch.setattr(document_jobs.settings, "document_worker_image", "")
    models = tmp_path / "ocr-models/ppocr"
    models.mkdir(parents=True)

    names = ("det.onnx", "rec_korean.onnx", "rec_korean.yml")
    (tmp_path / "ocr.sha256").write_text(
        "".join(f"{sha256(b'').hexdigest()}  /models/ppocr/{name}\n" for name in names)
    )
    for name in names:
        (models / name).touch()
    monkeypatch.setattr(document_jobs.settings, "document_ocr_enabled", False)
    assert not document_jobs.ocr_available()
    monkeypatch.setattr(document_jobs.settings, "document_ocr_enabled", True)
    assert document_jobs.ocr_available()
    (models / "det.onnx").write_bytes(b"corrupt")
    assert not document_jobs.ocr_available()
    (models / "det.onnx").unlink()
    assert not document_jobs.ocr_available()
