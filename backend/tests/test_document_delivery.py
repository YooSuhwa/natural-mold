import hashlib
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AnyMessage, ToolMessage

from app.agent_runtime.document_tools import DocumentTools, verify_citations
from app.services.document_jobs import ExtractedText
from tests.test_attachment_inputs import (
    AIMessage,
    AttachmentInputMiddleware,
    AttachmentInputs,
    ModelRequest,
    _file,
    _human,
    _pdf,
    _ref,
)


async def call(file, form, *, window=64000, question="비교", later=None, **kwargs):
    files = {file.id: file}
    receipt = AsyncMock()
    mid = AttachmentInputMiddleware(
        AttachmentInputs(
            files, False, load=AsyncMock(return_value=files), receipt=receipt, **kwargs
        ),
        context_window=window,
    )
    messages: list[AnyMessage] = [_human(question, [_ref(file, form)])]
    if later:
        messages.extend([AIMessage(content="보류"), _human(later, [])])
    handler = AsyncMock(return_value=AIMessage(content="ok [doc1]"))
    await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]), messages=messages, system_message=None
        ),
        handler,
    )
    return handler, receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [None, 4096, 512])
async def test_exact_text_or_no_call(tmp_path, window):
    f = _file(tmp_path, "ok.txt", "text/plain", b"ACTUAL-669")
    handler, _ = await call(f, "text", window=window)
    if window in {None, 512}:
        handler.assert_not_awaited()
    else:
        assert handler.await_count == 1 and handler.await_args
        assert "use as evidence" in str(handler.await_args.args[0].messages[0].content)
        assert "ACTUAL-669" in str(handler.await_args.args[0].messages[0].content)


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [None, "안녕하세요"])
async def test_partial_never_uses_natural_language_as_consent(tmp_path, later):
    f = _file(
        tmp_path,
        "partial.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        b"test",
    )
    text = ExtractedText("PARTIAL-669")
    text.partial = True
    handler, receipt = await call(
        f,
        "document",
        question="읽힌 범위만 사용하지 마세요",
        later=later,
        parse=AsyncMock(return_value=text),
    )
    if later:
        assert handler.await_args
        assert "PARTIAL-669" not in str(handler.await_args.args[0].messages[0].content)
    else:
        handler.assert_not_awaited()
    assert "cited': True" not in str(receipt.await_args_list)


@pytest.mark.asyncio
async def test_empty_scan_is_never_evidence(tmp_path):
    data = _pdf("")
    f = replace(
        _file(tmp_path, "p.pdf", "application/pdf", data), digest=hashlib.sha256(data).hexdigest()
    )
    handler, _ = await call(f, "pdf", recognize=AsyncMock(return_value={1: "OCR empty"}))
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_range_must_reach_model_before_citation(tmp_path):
    f = _file(tmp_path, "report.txt", "text/plain", b"A" * 10000 + b"\nEND")
    files = {f.id: f}
    tools = DocumentTools(AttachmentInputs(files, False, load=AsyncMock(return_value=files)))
    alias = tools.alias(f.id)
    handle = await tools.tools()[1].ainvoke({"alias": alias, "first": 1, "last": 2})
    human = _human("read", [_ref(f, "text")])
    msg = ToolMessage(content=handle, tool_call_id="range")
    request = SimpleNamespace(messages=[human, msg])
    expanded = [human.model_copy(update={"content": [{"type": "text", "text": "[omitted]"}]}), msg]
    receipts = await tools.fit(request, expanded, files, 64000)
    assert "END" not in expanded[-1].content
    assert "Cite [doc1:L1–2]" not in expanded[-1].content
    verify_citations(AIMessage(content="answer [doc1:L1–2]"), receipts)
    assert receipts[0]["unverified_citation"] and not receipts[0].get("cited")


@pytest.mark.asyncio
async def test_requested_blank_page_must_not_be_cited(tmp_path):
    f = _file(tmp_path, "two.pdf", "application/pdf", _pdf("first", ""))
    handler, _ = await call(f, "pdf", question="2쪽을 읽어줘")
    handler.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [None, 512])
async def test_direct_image_respects_input_budget(tmp_path, window):
    from tests.test_attachment_inputs import _png

    file = _file(tmp_path, "report.png", "image/png", _png())
    files = {file.id: file}
    mid = AttachmentInputMiddleware(
        AttachmentInputs(files, True, load=AsyncMock(return_value=files), receipt=AsyncMock()),
        context_window=window,
    )
    handler = AsyncMock(return_value=AIMessage(content="unreachable"))
    await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]),
            messages=[_human("이 이미지는?", [_ref(file, "image")])],
            system_message=None,
        ),
        handler,
    )
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_equal_images_with_distinct_ids_reach_model_once(tmp_path):
    import uuid

    from tests.test_attachment_inputs import _png

    data = _png()
    f = replace(
        _file(tmp_path, "one.png", "image/png", data), digest=hashlib.sha256(data).hexdigest()
    )
    other = replace(f, id=str(uuid.uuid4()), filename="two.png")
    files = {f.id: f, other.id: other}
    receipt = AsyncMock()
    mid = AttachmentInputMiddleware(
        AttachmentInputs(files, True, load=AsyncMock(return_value=files), receipt=receipt),
        context_window=64000,
    )
    handler = AsyncMock(return_value=AIMessage(content="ok"))
    await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]),
            messages=[_human("compare", [_ref(f, "image"), _ref(other, "image")])],
            system_message=None,
        ),
        handler,
    )
    assert handler.await_args
    assert receipt.await_args
    entries = receipt.await_args.args[0]
    assert len(entries) == 1 and not entries[0].get("omitted_reason")
    assert (
        sum(b.get("type") == "image" for b in handler.await_args.args[0].messages[0].content) == 1
    )


@pytest.mark.asyncio
async def test_all_unread_locations_survive_explicit_page_request(tmp_path):
    data = _pdf("native", "", "")
    f = replace(
        _file(tmp_path, "scan.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    hold = AsyncMock()
    handler, _ = await call(
        f,
        "pdf",
        question="2쪽을 확인해 줘",
        recognize=AsyncMock(return_value={2: "OCR failed", 3: "OCR failed"}),
        hold=hold,
    )
    handler.assert_not_awaited()
    assert hold.await_args and hold.await_args.args[2][f.id] == [2, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "profile_limit", "delivers"), [(64, 4096, True), (1568, 4096, False), (64, 900, False)]
)
async def test_active_model_limit_and_image_resolution(tmp_path, size, profile_limit, delivers):
    from tests.test_attachment_inputs import _png

    f = _file(tmp_path, "image.png", "image/png", _png((size, size)))
    files = {f.id: f}
    mid = AttachmentInputMiddleware(
        AttachmentInputs(files, True, load=AsyncMock(return_value=files), receipt=AsyncMock()),
        context_window=64000,
    )
    handler = AsyncMock(return_value=AIMessage(content="ok"))
    model = FakeMessagesListChatModel(responses=[])
    from app.agent_runtime.model_provider_builders import _apply_context_window_profile

    model.profile = {"max_input_tokens": profile_limit}
    _apply_context_window_profile(model, 64000)
    model = model.model_copy()
    await mid.awrap_model_call(
        ModelRequest(
            model=model, messages=[_human("compare", [_ref(f, "image")])], system_message=None
        ),
        handler,
    )
    assert handler.await_count == int(delivers)


@pytest.mark.asyncio
async def test_page_request_reaches_ocr_before_selection(tmp_path):
    data = _pdf("native", "")
    f = replace(
        _file(tmp_path, "scan.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    recognize = AsyncMock(return_value={2: "scanned"})
    handler, _ = await call(f, "pdf", question="2쪽을 읽어줘", recognize=recognize)
    assert handler.await_args and "scanned" in str(handler.await_args.args[0].messages)
    recognize.assert_awaited_once_with(f.id, f.path, f.digest, 2)


@pytest.mark.asyncio
async def test_retarget_suppressed_scan_uses_only_complete_page(tmp_path):
    data = _pdf("", "")
    f = replace(
        _file(tmp_path, "scans.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    files = {f.id: f}
    receipt = AsyncMock()
    recognize = AsyncMock(
        side_effect=[{1: "first", 2: "OCR limit reached"}, {1: "OCR limit reached", 2: "second"}]
    )
    mid = AttachmentInputMiddleware(
        AttachmentInputs(
            files, False, recognize=recognize, load=AsyncMock(return_value=files), receipt=receipt
        ),
        context_window=64000,
    )
    handler = AsyncMock(return_value=AIMessage(content="answer [doc1:p2]"))

    async def ask(question):
        request = ModelRequest(
            model=FakeMessagesListChatModel(responses=[]),
            messages=[_human(question, [_ref(f, "pdf")])],
            system_message=None,
        )
        await mid.awrap_model_call(request, handler)

    await ask("전체를 읽어줘")
    handler.assert_not_awaited()
    await ask("2쪽을 확인해 줘")
    assert handler.await_args
    content = str(handler.await_args.args[0].messages[0].content)
    assert "second" in content and "first" not in content
    assert receipt.await_args and receipt.await_args.args[0][0]["cited"]
    assert recognize.await_count == 2
    await ask("2쪽을 다시 확인해 줘. 1,234가 맞아?")
    assert handler.await_count == 2 and recognize.await_count == 2
    await ask("1·2쪽을 비교해 줘")
    await ask("1ㆍ2쪽 비교")
    await ask("2쪽부터 끝까지 읽어 줘")
    await ask("from page 2 onwards")
    await ask("1~2쪽을 모두 비교해 줘")
    await ask("2쪽 내용과 1쪽 내용을 비교해 줘")
    assert handler.await_count == 2


@pytest.mark.asyncio
async def test_invalid_png_is_not_forwarded(tmp_path):
    f = _file(tmp_path, "invalid.png", "image/png", b"not a png")
    files = {f.id: f}
    handler = AsyncMock(return_value=AIMessage(content="unreachable"))
    mid = AttachmentInputMiddleware(
        AttachmentInputs(files, True, receipt=AsyncMock()), context_window=64000
    )
    await mid.awrap_model_call(
        ModelRequest(
            model=FakeMessagesListChatModel(responses=[]),
            messages=[_human("image", [_ref(f, "image")])],
            system_message=None,
        ),
        handler,
    )
    handler.assert_not_awaited()


def test_input_budget_reserves_tool_arguments():
    from langchain_core.tools import StructuredTool

    from app.agent_runtime.document_tools import input_limit

    def search(query: str) -> str:
        return query

    tool = StructuredTool.from_function(search, description="lookup")
    request = SimpleNamespace(messages=[], tools=[tool])
    with_args = input_limit(4096, request)
    request.tools = [tool.description]
    assert with_args < input_limit(4096, request)


@pytest.mark.asyncio
@pytest.mark.parametrize(("window", "padding"), [(64000, 0), (4096, 1900)])
async def test_equal_pdfs_share_a_complete_requested_page(tmp_path, window, padding):
    import uuid

    data = _pdf("", "")
    f = replace(
        _file(tmp_path, "scan.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    other = replace(f, id=str(uuid.uuid4()), filename="copy.pdf")
    files = {f.id: f, other.id: other}
    receipt = AsyncMock()
    mid = AttachmentInputMiddleware(
        AttachmentInputs(
            files,
            False,
            recognize=AsyncMock(
                return_value={1: "OCR failed", 2: "x" * padding + "complete result"}
            ),
            load=AsyncMock(return_value=files),
            receipt=receipt,
        ),
        context_window=window,
    )
    handler = AsyncMock(return_value=AIMessage(content="answer [doc1:p2]"))
    request = ModelRequest(
        model=FakeMessagesListChatModel(responses=[]),
        messages=[_human("2쪽 읽어줘", [_ref(f, "pdf"), _ref(other, "pdf")])],
        system_message=None,
    )
    await mid.awrap_model_call(request, handler)
    assert handler.await_args
    assert str(handler.await_args.args[0].messages[0].content).count("complete result") == 1
    assert receipt.await_args and len(receipt.await_args.args[0]) == 1
    assert receipt.await_args.args[0][0]["cited"]
