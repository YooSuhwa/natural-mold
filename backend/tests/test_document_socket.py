import asyncio
import json

import pytest

from app.services import document_jobs


@pytest.mark.asyncio
@pytest.mark.parametrize(("ocr", "suffix"), [(False, ".docx"), (True, ".docx+ocr")])
async def test_reader_stream_returns_output_and_fails_closed(tmp_path, monkeypatch, ocr, suffix):
    monkeypatch.setattr(document_jobs.settings, "document_ocr_enabled", ocr)
    monkeypatch.chdir(tmp_path)
    path = "doc.sock"

    async def serve(reader, writer):
        if not (line := await reader.readline()):
            writer.close()
            return
        header = json.loads(line)
        assert header["suffix"] == suffix
        body = await reader.readexactly(header["size"])
        writer.write(b"0\n" + json.dumps({"text": body.decode(), "warnings": 0}).encode())
        await writer.drain()
        writer.close()

    monkeypatch.setattr(document_jobs.settings, "document_worker_socket", path)
    async with await asyncio.start_unix_server(serve, path):
        assert await document_jobs.parse_document(b"sample", ".docx") == ("sample", 0)
    assert not document_jobs.worker_available()
    with pytest.raises((ValueError, OSError)):
        await document_jobs.parse_document(b"sample", ".docx")
