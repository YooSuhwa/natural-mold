import uuid
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime.attachment_inputs import AttachmentFile, AttachmentInputMiddleware
from app.config import settings
from app.services.artifacts import document_engine
from app.services.chat.attachment_inputs import scoped_attachment_loader
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("printing", [False, True])
@pytest.mark.parametrize(
    ("ext", "target"),
    [
        ("docx", "hwpx"),
        ("pdf", "md"),
        ("xlsx", "csv"),
        ("hwpx", "hwp"),
        ("hwp", "hwpx"),
        ("md", "docx"),
    ],
)
async def test_conversion_tool_requires_one_working_document_and_exact_format(
    tmp_path, monkeypatch, ext, target, printing
):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(document_engine, "enabled", lambda key: key != "print" or printing)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    key = str(uuid.uuid4())
    file = AttachmentFile(key, "문서." + ext, "application/octet-stream", tmp_path / "input")

    def load(files, allow, required=None):
        return scoped_attachment_loader(
            unit_context(TEST_USER_ID),
            uuid.uuid4(),
            uuid.uuid4(),
            False,
            files,
            allow_edit=allow,
            required=frozenset(files if required is None else required),
        )

    assert load({key: file}, False).propose_conversion is None
    assert load({key: file, "another": file}, True).propose_conversion is None
    monkeypatch.setattr(settings, "document_word_import_enabled", False)
    assert load({key: file}, True).propose_word_import is None
    monkeypatch.setattr(settings, "document_word_import_enabled", True)
    old = AttachmentFile(str(uuid.uuid4()), "옛 첨부.html", "text/html", tmp_path / "history")
    assert load({old.id: old}, True, [key]).propose_edit is None
    monkeypatch.setattr(settings, "document_hangul_pdf_enabled", True)
    inputs = load({old.id: old, key: file}, True, [key])
    assert bool(inputs.propose_word_import) == (ext in ("hwp", "hwpx"))
    assert bool(inputs.propose_hangul_import) == (ext == "md")
    assert inputs.conversion_format == target and inputs.propose_conversion
    assert bool(inputs.propose_edit) == (ext == "md")
    has_pdf = ext in ("hwp", "hwpx") or (printing and ext != "pdf")
    assert bool(inputs.propose_pdf) == has_pdf
    assert bool(inputs.propose_sheet) == (ext == "xlsx")
    sheet = AsyncMock(return_value="selected")
    to_hangul = AsyncMock(return_value="han")
    to_pdf = AsyncMock(return_value="page")
    submit = AsyncMock(return_value="staged")
    word = AsyncMock(return_value="word")
    mid = AttachmentInputMiddleware(
        replace(
            inputs,
            propose_conversion=submit,
            propose_hangul_import=to_hangul if inputs.propose_hangul_import else None,
            propose_sheet=sheet if inputs.propose_sheet else None,
            propose_pdf=to_pdf if inputs.propose_pdf else None,
            propose_word_import=word if inputs.propose_word_import else None,
            load=AsyncMock(return_value={key: file, old.id: old}),
        )
    )
    mid._documents.aliases[key] = "doc1"
    mid._documents.aliases[old.id] = "doc2"
    name = "propose_word_conversion" if ext == "md" else "propose_document_conversion"
    tool = next(t for t in mid.tools if t.name == name)
    args = {"alias": "doc1"}
    if ext == "md":
        extra = next(t for t in mid.tools if t.name == "propose_document_conversion")
        assert await extra.ainvoke({**args, "target_format": "hwpx"}) == "han"
        to_hangul.assert_awaited_once_with(key)
        if printing:
            assert await extra.ainvoke({**args, "target_format": "pdf"}) == "page"
            to_pdf.assert_awaited_once_with(key)
        else:
            assert "Unsupported" in await extra.ainvoke({**args, "target_format": "pdf"})
    if ext != "md":
        wrong = "md" if target != "md" else "csv"
        assert "Unsupported" in await tool.ainvoke({**args, "target_format": wrong})
        submit.assert_not_called()
        if ext in ("hwpx", "hwp"):
            assert await tool.ainvoke({**args, "target_format": "docx"}) == "word"
            word.assert_awaited_once_with(key)
            submit.assert_not_called()
        else:
            assert "Unsupported" in await tool.ainvoke({**args, "target_format": "docx"})
        if has_pdf:
            assert await tool.ainvoke({**args, "target_format": "pdf"}) == "page"
            to_pdf.assert_awaited_once_with(key)
        else:
            assert "Unsupported" in await tool.ainvoke({**args, "target_format": "pdf"})
        args["target_format"] = target
        result = await tool.ainvoke({**args, "sheet_name": "발주"})
        if ext == "xlsx":
            assert result == "selected"
            sheet.assert_awaited_once_with(key, "발주")
        else:
            assert "Unsupported" in result
            sheet.assert_not_called()
    assert "unavailable" in await tool.ainvoke({**args, "alias": "doc2"})
    submit.assert_not_called()
    assert await tool.ainvoke(args) == "staged"
    submit.assert_awaited_once_with(key)


@pytest.mark.parametrize("ext", ["pdf", "hwpx", "hwp", "xlsx", "docx", "pptx"])
def test_binary_binding_requires_chat_reader(monkeypatch, ext):
    from fastapi import HTTPException

    from app.models.conversation_artifact import ConversationArtifact
    from app.services.artifacts.working_document import check_binding

    item = ConversationArtifact(extension=ext, size_bytes=20)
    monkeypatch.setattr(document_engine, "enabled", lambda _: True)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    monkeypatch.setattr(settings, "document_read_v2", False)
    with pytest.raises(HTTPException, match="DOCUMENT_READING_DISABLED"):
        check_binding(item)
    monkeypatch.setattr(settings, "document_read_v2", True)
    monkeypatch.setattr(settings, "document_parse_formats", "")
    if ext != "pdf":
        with pytest.raises(HTTPException, match="DOCUMENT_READING_DISABLED"):
            check_binding(item)
        monkeypatch.setattr(settings, "document_parse_formats", ext)
    check_binding(item)
    item.size_bytes = (4 if ext in ("pdf", "hwp") else 20) * 1024**2 + 1
    with pytest.raises(HTTPException, match="DOCUMENT_TOO_LARGE"):
        check_binding(item)
