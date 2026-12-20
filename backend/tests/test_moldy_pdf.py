import hashlib
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime.attachment_contract import MAX_TEXT_CHARS, watch_document_hold
from app.storage.document_formats import PdfPages
from tests.test_attachment_inputs import _file, _pdf
from tests.test_document_delivery import call


@pytest.mark.parametrize("worker", [True, False])
async def test_pdf_explains_unread_pages_and_allows_targeted_read(
    tmp_path: Path, worker: bool
) -> None:
    data = _pdf("BOOKS 47", "", "LOANS 12")
    pdf = replace(
        _file(tmp_path, "books.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    recognize = (
        AsyncMock(return_value=PdfPages({1: "BOOKS 47", 3: "LOANS 12"}, {})) if worker else None
    )
    hold = AsyncMock()
    with watch_document_hold() as messages:
        handler, receipt = await call(
            pdf, "pdf", question="전체 요약", hold=hold, recognize=recognize
        )
    handler.assert_not_awaited()
    receipt.assert_not_awaited()
    assert hold.await_args and hold.await_args.args[2][pdf.id] == [2]
    assert len(messages) == 1 and "2쪽" in messages[0] and "텍스트 파일" in messages[0]
    assert "LOANS" not in messages[0]
    handler, receipt = await call(
        pdf, "pdf", question="3쪽 수치만 알려 주세요", recognize=recognize
    )
    assert handler.await_args and "LOANS 12" in str(handler.await_args.args[0].messages[0].content)
    assert receipt.await_args and receipt.await_args.args[0][0]["page"] == 3


async def test_pdf_reports_omitted_tail_and_requested_page_can_be_recovered(tmp_path: Path) -> None:
    data = _pdf("X" * (MAX_TEXT_CHARS - 12), "CUSTOM FIGURE 35", "LAST 84")
    pdf = _file(tmp_path, "figures.pdf", "application/pdf", data)
    hold = AsyncMock()
    with watch_document_hold() as messages:
        handler, receipt = await call(pdf, "pdf", hold=hold)
    handler.assert_not_awaited()
    receipt.assert_not_awaited()
    assert hold.await_args and pdf.id in hold.await_args.args[1]
    assert "2쪽" in messages[0] and "3쪽" in messages[0]
    assert "쪽을 지정" in messages[0] and "CUSTOM" not in messages[0]
    handler, receipt = await call(pdf, "pdf", question="3쪽 수치는?")
    assert handler.await_args and "LAST 84" in str(handler.await_args.args[0].messages[0].content)
    assert receipt.await_args and not receipt.await_args.args[0][0]["partial"]


@pytest.mark.parametrize("data", [_pdf("", ""), b"%PDF-1.4\ninvalid PDF"], ids=["blank", "invalid"])
async def test_unreadable_pdf_offers_text_without_a_model_call(tmp_path: Path, data: bytes) -> None:
    pdf = _file(tmp_path, "blank.pdf", "application/pdf", data)
    with watch_document_hold() as messages:
        handler, receipt = await call(pdf, "pdf", hold=AsyncMock())
    handler.assert_not_awaited()
    receipt.assert_not_awaited()
    assert len(messages) == 1
    assert "PDF" in messages[0] and "텍스트 파일" in messages[0]


async def test_completed_ocr_page_is_not_reported_as_a_gap(tmp_path: Path) -> None:
    data = _pdf("BOOKS 47", "", "LOANS 12")
    pdf = replace(
        _file(tmp_path, "mixed.pdf", "application/pdf", data),
        digest=hashlib.sha256(data).hexdigest(),
    )
    recognize = AsyncMock(return_value=PdfPages({1: "BOOKS 47", 3: "LOANS 12"}, {2: "OCR 35"}))
    hold = AsyncMock()
    with watch_document_hold() as messages:
        handler, receipt = await call(pdf, "pdf", hold=hold, recognize=recognize)
    hold.assert_not_awaited()
    assert not messages
    assert handler.await_args and "OCR 35" in str(handler.await_args.args[0].messages[0].content)
    assert receipt.await_args and not receipt.await_args.args[0][0]["partial"]


async def test_budget_shorter_than_pdf_explains_how_to_narrow_range(tmp_path: Path) -> None:
    pdf = _file(tmp_path, "long.pdf", "application/pdf", _pdf("X" * 6000, "END 991"))
    hold = AsyncMock()
    with watch_document_hold() as messages:
        handler, receipt = await call(pdf, "pdf", window=4096, hold=hold)
    handler.assert_not_awaited()
    receipt.assert_not_awaited()
    assert len(messages) == 1 and "입력 한도" in messages[0] and "쪽을 지정" in messages[0]
    assert hold.await_args and pdf.id not in hold.await_args.args[1]
    handler, receipt = await call(pdf, "pdf", window=4096, question="2쪽 수치는?")
    assert handler.await_args and "END 991" in str(handler.await_args.args[0].messages[0].content)
    assert receipt.await_args and not receipt.await_args.args[0][0]["partial"]


async def test_previous_pdf_with_gaps_is_not_evidence_for_new_topic(tmp_path: Path) -> None:
    pdf = _file(tmp_path, "report.pdf", "application/pdf", _pdf("DETAILS-840", "", "LAST 991"))
    handler, receipt = await call(pdf, "pdf", later="새 질문입니다.")
    assert handler.await_args and "DETAILS-840" not in str(handler.await_args.args[0].messages)
    assert "cited': True" not in str(receipt.await_args_list)


async def test_no_input_capacity_explains_why_a_valid_pdf_is_held(tmp_path: Path) -> None:
    pdf = _file(tmp_path, "book.pdf", "application/pdf", _pdf("BOOKS 47", "LOANS 84"))
    hold = AsyncMock()
    with watch_document_hold() as messages:
        handler, receipt = await call(pdf, "pdf", window=512, hold=hold)
    handler.assert_not_awaited()
    receipt.assert_not_awaited()
    assert len(messages) == 1
    assert "입력 한도" in messages[0] and "새 대화" in messages[0]
    assert "LOANS" not in messages[0] and "읽힌 범위만" not in messages[0]
    assert hold.await_args and pdf.id not in hold.await_args.args[1]
