import asyncio
import base64
import json
import os
import sys

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import document_engine


@pytest.fixture
def printing(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "b" * 64)
    monkeypatch.setattr(settings, "document_hangul_image", "sha256:" + "c" * 64)
    monkeypatch.setattr(document_engine.shutil, "which", lambda cmd: cmd)


@pytest.mark.asyncio
async def test_print_needs_its_own_pinned_offline_worker(printing, monkeypatch):
    commands = []
    spawn = asyncio.create_subprocess_exec

    async def launch(*args, **kwargs):
        commands.append(args)
        return await spawn(
            sys.executable, "-c", "import sys;sys.stdin.read();print('pdf')", **kwargs
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE"):
        await document_engine.run("print", "docx", "pdf", b"test")
    assert not commands
    pin = "sha256:" + "d" * 64
    monkeypatch.setattr(settings, "document_print_image", pin)
    assert await document_engine.run("print", "docx", "pdf", b"test") == b"pdf\n"
    assert commands[-1][-1] == pin
    assert {
        "--read-only",
        "--cap-drop=ALL",
        "--network=none",
        "--security-opt=no-new-privileges",
        "--user=1001:1001",
        "--pull=never",
        "--memory=3600m",
        "--cpus=3",
    } <= set(commands[-1])
    monkeypatch.setattr(settings, "app_env", "prod")
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE"):
        await document_engine.run("print", "docx", "pdf", b"test")
    assert len(commands) == 1


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DOCUMENT_PRINT_IMAGE"), reason="Requires the isolated print image"
)
@pytest.mark.parametrize("ext", ["pptx", "xlsx", "docx", "md", "html"])
async def test_real_offline_print_and_reopen(ext, monkeypatch):
    from uuid import uuid4

    from app.services.artifacts import office_generation, printed_documents
    from tests.test_office_generation import SPECS, chart_slides, with_chart

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_slide_charts_enabled", True)
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_print_image", os.environ["TEST_DOCUMENT_PRINT_IMAGE"])
    if ext in ("html", "md"):
        data = (
            "<h1>지역별 명세</h1><p>서울 120건</p>"
            if ext == "html"
            else "# 지역별 명세\n\n서울 120건"
        ).encode()
    else:
        doc = {"docx": SPECS[4], "pptx": chart_slides(), "xlsx": with_chart()}[ext]
        req = office_generation.OfficeRequest.model_validate(
            {
                "target_conversation_id": uuid4(),
                "request_id": uuid4(),
                "title": "거래 명세",
                "document": doc,
            }
        )
        data = await office_generation.build_document(req)
    result = await printed_documents.export(ext, data, {})
    assert result.startswith(b"%PDF-") and result.rstrip().endswith(b"%%EOF")
    pages = json.loads(await document_engine.run("render", "pdf", "pdf", result))
    assert len(pages) == (3 if ext == "pptx" else 1)
    for page in pages:
        assert base64.b64decode(page["png"], validate=True).startswith(b"\x89PNG\r\n\x1a\n")
    assert "서울" in pages[0]["text"]
    if ext == "xlsx":
        assert "241000" in pages[0]["text"]
    if ext == "pptx":
        assert all((p["width"], p["height"]) == (960, 540) for p in pages)


@pytest.mark.parametrize(
    "body",
    [
        '<p onclick="alert(1)">sample</p>',
        "<script>document.write(1)</script>",
        '<img src="https://example.org/a.png">',
        '<img src="../hidden.png">',
        "<style>body { background:url(https://example.org) }</style>",
        "<div>unclosed",
    ],
)
@pytest.mark.asyncio
async def test_print_rejects_unapproved_html_before_running(body, monkeypatch):
    from app.services.artifacts import printed_documents

    async def forbidden(*args, **kwargs):
        pytest.fail("No renderer should run")

    monkeypatch.setattr(document_engine, "run", forbidden)
    with pytest.raises(HTTPException, match="CONVERSION_LOSS"):
        await printed_documents.export("html", body.encode(), {})


def test_missing_pages_pictures_and_changed_numbers_stop_export():
    from app.services.artifacts.printed_documents import PageContent, compare

    page = {"text": "서울120", "images": [{}]}
    source = [PageContent("서울 120", 1)]
    compare("pptx", source, [page])
    for pages in ([], [page, page], [dict(page, text="서울130")], [dict(page, images=[])]):
        with pytest.raises(ValueError, match="Missing content|zip|Printed text"):
            compare("pptx", source, pages)


def test_chart_must_match_labels_axis_and_heights():
    from app.services.artifacts.print_charts import Bars

    chart = Bars(["서울", "부산"], ["판매"], [[40], [20]], True, False, "")
    caption = "01020304050서울부산4020판매"
    boxes: list[list[float]] = [[0, 20, 10, 100], [20, 20, 30, 60]]
    chart.check(caption, boxes)
    for wrong in (
        caption.replace("4020", "4030"),
        caption.replace("서울", "대전"),
        "999" + caption,
    ):
        with pytest.raises(ValueError, match="labels|scale"):
            chart.check(wrong, boxes)
    with pytest.raises(ValueError, match="heights"):
        chart.check(caption, [boxes[0], [20, 20, 30, 80]])


@pytest.mark.asyncio
async def test_printer_rejects_queued_work_after_replacement(printing, monkeypatch):
    from unittest.mock import AsyncMock

    start = AsyncMock(side_effect=AssertionError("A stale request started a printer"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(settings, "document_print_image", "sha256:" + "e" * 64)
    monkeypatch.setattr(document_engine, "PRINT_LIMIT", asyncio.Semaphore(1))
    async with document_engine.PRINT_LIMIT:
        waiting = asyncio.create_task(document_engine.run("print", "docx", "pdf", b"old"))
        await asyncio.sleep(0)
        monkeypatch.setattr(settings, "document_print_image", "sha256:" + "f" * 64)
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_CHANGED"):
        await waiting
    start.assert_not_called()


@pytest.mark.asyncio
async def test_changed_auditor_does_not_receive_pdf_from_prior_build(printing, monkeypatch):
    from app.services.artifacts import printed_documents

    monkeypatch.setattr(settings, "document_print_image", "sha256:" + "e" * 64)

    async def switch(action, *args, **kwargs):
        assert action == "print"
        monkeypatch.setattr(settings, "document_hangul_image", "sha256:" + "d" * 64)
        return b"old PDF"

    monkeypatch.setattr(document_engine, "run", switch)
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_CHANGED"):
        await printed_documents.export("html", b"<p>old</p>", {})


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("TEST_DOCUMENT_PRINT_IMAGE"), reason="Requires the isolated print image"
)
async def test_cancel_running_guest_and_invalidate_queued_work(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_print_image", os.environ["TEST_DOCUMENT_PRINT_IMAGE"])
    monkeypatch.setattr(document_engine, "PRINT_LIMIT", asyncio.Semaphore(1))
    spawn = asyncio.create_subprocess_exec
    names = []

    async def launch(*args, **kwargs):
        if args[:2] == ("docker", "run"):
            names.append(args[args.index("--name") + 1])
        return await spawn(*args, **kwargs)

    async def running(name):
        proc = await spawn(
            "docker",
            "ps",
            "-a",
            "--filter",
            "name=^/" + name + "$",
            "--format",
            "{{.Names}} {{.State}}",
            stdout=asyncio.subprocess.PIPE,
        )
        data, _ = await proc.communicate()
        assert proc.returncode == 0
        return data.decode().strip()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    active = asyncio.create_task(document_engine.run("print", "md", "pdf", b"# Synthetic test"))
    try:
        async with asyncio.timeout(20):
            while not names or await running(names[0]) != names[0] + " running":
                if active.done():
                    pytest.fail("Print guest did not start")
                await asyncio.sleep(0.2)
        pending = asyncio.create_task(document_engine.run("print", "md", "pdf", b"# Waiting"))
        await asyncio.sleep(0)
        assert not pending.done()
        monkeypatch.setattr(settings, "document_print_image", "")
    finally:
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_CHANGED"):
        await pending
    assert len(names) == 1 and not await running(names[0])
    assert not document_engine.PRINT_LIMIT.locked()
