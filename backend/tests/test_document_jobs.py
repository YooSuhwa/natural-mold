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
    with pytest.raises(ValueError, match="Unknown document"):
        await read.ainvoke({**args, "alias": "../file.pdf"})
    handle = await read.ainvoke(args)
    assert "last" not in handle
    request = SimpleNamespace(
        messages=[HumanMessage("question"), ToolMessage(content=handle, tool_call_id="read")]
    )
    expanded = list(request.messages)
    await tools.fit(request, expanded, {file.id: file}, 16000)
    assert expanded[1].content == "[3쪽] last"
    assert request.messages[1].content == handle
    valid = False
    with pytest.raises(ValueError, match="Document unavailable"):
        await tools.fit(request, expanded, {file.id: file}, 16000)
