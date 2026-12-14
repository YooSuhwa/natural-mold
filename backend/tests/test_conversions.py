import hashlib
import io
import os
import uuid
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import conversions
from tests.artifact_test_helpers import seed_artifact_conversation

PATH = "/api/documents/convert"
TEXT = "# 행사 안내\n\n담당자 김하늘\n\n| 지역 | 출고 |\n| --- | --- |\n| 부산 | 36 |\n".encode()


@pytest.fixture
async def upload(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "docs"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(
        settings,
        "document_engine_image",
        os.getenv("TEST_DOCUMENT_ENGINE_IMAGE", "sha256:" + "a" * 64),
    )
    cid, _ = await seed_artifact_conversation()
    res = await client.post("/api/uploads", files={"file": ("안내.md", TEXT, "text/markdown")})
    assert res.status_code == 201
    return {
        "request_id": str(uuid.uuid4()),
        "target_conversation_id": str(cid),
        "source": "attachment",
        "source_id": res.json()["id"],
        "source_sha256": hashlib.sha256(TEXT).hexdigest(),
        "target_format": "docx",
        "accept_layout_changes": True,
    }


@pytest.mark.asyncio
async def test_guard_conversion(client, upload, monkeypatch):
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    for diff, status in [
        ({"source_sha256": "a" * 64}, 409),
        ({"accept_layout_changes": False}, 422),
        ({"source_id": str(uuid.uuid4())}, 404),
        ({"target_format": "hwp"}, 422),
    ]:
        assert (await client.post(PATH, json={**upload, **diff})).status_code == status

    async def fail(*args, **kwargs):
        raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED")

    monkeypatch.setattr(conversions.document_engine, "run", fail)
    assert (await client.post(PATH, json=upload)).status_code == 503
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_convert_upload_and_artifact(client, upload):
    row = await client.post(PATH, json=upload)
    assert row.status_code == 201, row.text
    token = {key: upload[key] for key in ("request_id", "target_conversation_id")}
    assert (await client.post(PATH + "/cancel", json=token)).json() == {"canceled": False}
    assert (await client.post(PATH, json=upload)).json() == row.json()
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT
    original = (
        await client.post(
            "/api/documents/working-copies",
            json={
                "target_conversation_id": upload["target_conversation_id"],
                "source_attachment_id": upload["source_id"],
                "expected_sha256": upload["source_sha256"],
                "request_id": str(uuid.uuid4()),
                "intent": "resume",
            },
        )
    ).json()
    body = {
        **upload,
        "request_id": str(uuid.uuid4()),
        "source": "artifact",
        "source_id": original["artifact_id"],
        "source_version_id": original["version_id"],
    }
    converted = await client.post(PATH, json=body)
    assert converted.status_code == 201, converted.text
    result = converted.json()
    assert result["version_number"] == 1 and result["artifact_id"] != original["artifact_id"]
    assert (
        await client.get("/api/artifacts/" + original["artifact_id"] + "/download")
    ).content == TEXT
    data = (await client.get("/api/artifacts/" + result["artifact_id"] + "/download")).content
    assert "부산".encode() in ZipFile(io.BytesIO(data)).read("word/document.xml")


def test_block_missing_image():
    with pytest.raises(ValueError, match="Missing image"):
        conversions.markdown(b"Title\n\n![figure](assets/chart.png)", {})


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_image_manifest_roundtrip(client, upload):
    import base64

    icon = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC"
    )

    async def add(name, mime, data):
        r = await client.post("/api/uploads", files={"file": (name, data, mime)})
        assert r.status_code == 201
        return r.json()["id"]

    text = TEXT + b"\n![figure](assets/chart.png)"
    source = await add("figures.md", "text/markdown", text)
    image = await add("chart.png", "image/png", icon)
    digest = hashlib.sha256(text).hexdigest()
    copy = await client.post(
        "/api/documents/working-copies",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "source_attachment_id": source,
            "expected_sha256": digest,
            "request_id": str(uuid.uuid4()),
            "intent": "resume",
            "resources": [
                {
                    "path": "assets/chart.png",
                    "attachment_id": image,
                    "sha256": hashlib.sha256(icon).hexdigest(),
                }
            ],
        },
    )
    assert copy.status_code == 201
    source_doc = copy.json()
    body = {
        **upload,
        "source": "artifact",
        "source_id": source_doc["artifact_id"],
        "source_version_id": source_doc["version_id"],
        "source_sha256": digest,
    }
    converted = await client.post(PATH, json=body)
    assert converted.status_code == 201, converted.text
    raw = (
        await client.get("/api/artifacts/" + converted.json()["artifact_id"] + "/download")
    ).content
    with ZipFile(io.BytesIO(raw)) as z:
        assert [z.read(n) for n in z.namelist() if n.startswith("word/media/")] == [icon]


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_HANGUL_IMAGE"), reason="Requires Hangul engine")
async def test_hangul_conversion_both_directions(upload, monkeypatch, client):
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    doc = await client.post(
        "/api/documents/generate-hwpx",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "title": "접수 대장",
            "paragraphs": ["12월 18일"],
            "request_id": str(uuid.uuid4()),
            "headers": ["항목", "내용"],
            "rows": [["담당자", "김하늘"], ["지역", "서울"]],
        },
    )
    assert doc.status_code == 201, doc.text
    source = doc.json()
    for target in ["hwp", "hwpx"]:
        request = {
            **upload,
            "request_id": str(uuid.uuid4()),
            "source": "artifact",
            "source_id": source["artifact_id"],
            "source_version_id": source["version_id"],
            "source_sha256": source["sha256"],
            "target_format": target,
        }
        response = await client.post(PATH, json=request)
        assert response.status_code == 201, response.text
        assert (await client.post(PATH, json=request)).json() == response.json()
        assert response.json()["artifact_id"] != source["artifact_id"]
        source = response.json()


@pytest.mark.asyncio
async def test_check_access_again_after_engine_returns(client, upload, monkeypatch):
    from app.models.message_attachment import MessageAttachment
    from tests.conftest import TestSession

    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")

    async def revoke(*args, **kwargs):
        async with TestSession() as db:
            row = await db.get(MessageAttachment, uuid.UUID(upload["source_id"]))
            assert row
            await db.delete(row)
            await db.commit()
        return b"must never be published"

    monkeypatch.setattr(conversions, "build", revoke)
    response = await client.post(PATH, json=upload)
    assert response.status_code == 404
    items = await client.get(f"/api/conversations/{upload['target_conversation_id']}/artifacts")
    assert not any(item["display_name"] == "안내.docx" for item in items.json())


@pytest.mark.asyncio
async def test_disabled_flag_at_publication(client, upload, monkeypatch):
    from app.services.artifacts import working_copies

    async def block(*args, **kwargs):
        monkeypatch.setattr(settings, "document_editor_enabled", False)
        return b"unexpected"

    async def no_publish(*args, **kwargs):
        pytest.fail("A disabled conversion must never publish bytes")

    monkeypatch.setattr(conversions, "build", block)
    monkeypatch.setattr(working_copies, "register_document", no_publish)
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    response = await client.post(PATH, json=upload)
    assert response.status_code == 503


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_long_markdown_reads_and_converts_through_last_multibyte_character(client, upload):
    from defusedxml import ElementTree

    raw = ("가" * 350000 + "\r\n\r\n문서 마지막 확인").encode()
    incoming = await client.post("/api/uploads", files={"file": ("전체.md", raw, "text/markdown")})
    assert incoming.status_code == 201
    ref = incoming.json()["id"]
    digest = hashlib.sha256(raw).hexdigest()
    created = await client.post(
        "/api/documents/working-copies",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "source_attachment_id": ref,
            "expected_sha256": digest,
            "request_id": str(uuid.uuid4()),
            "intent": "resume",
        },
    )
    assert created.status_code == 201, created.text
    copy = created.json()
    assert copy["sha256"] == digest
    url = f"/api/artifacts/{copy['artifact_id']}"
    read = await client.get(url + "/content?full_text=true&version_id=" + copy["version_id"])
    assert read.content == raw
    for item in (
        {"source": "attachment", "source_id": ref},
        {
            "source": "artifact",
            "source_id": copy["artifact_id"],
            "source_version_id": copy["version_id"],
        },
    ):
        converted = await client.post(
            PATH, json={**upload, **item, "source_sha256": digest, "request_id": str(uuid.uuid4())}
        )
        assert converted.status_code == 201, converted.text
        output = await client.get("/api/artifacts/" + converted.json()["artifact_id"] + "/download")
        root = ElementTree.fromstring(ZipFile(io.BytesIO(output.content)).read("word/document.xml"))
        text = "".join(n.text or "" for n in root.findall(".//{*}t"))
        assert text.count("가") == 350000 and text.endswith("문서 마지막 확인")
    assert (await client.get(url + "/download")).content == raw
    assert (await client.get("/api/uploads/" + ref)).content == raw


@pytest.mark.asyncio
async def test_cancel_at_publication_and_replay(client, upload, monkeypatch):
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    token = {key: upload[key] for key in ("request_id", "target_conversation_id")}
    cancel = PATH + "/cancel"
    denied = {**token, "target_conversation_id": str(uuid.uuid4())}
    assert (await client.post(cancel, json=denied)).status_code == 404
    attempts = []

    async def cancel_before_return(*args, **kwargs):
        attempts.append(True)
        for _ in range(2):
            response = await client.post(cancel, json=token)
            assert response.status_code == 200 and response.json() == {"canceled": True}
        return b"must not be published"

    monkeypatch.setattr(conversions, "build", cancel_before_return)
    for _ in range(2):
        response = await client.post(PATH, json=upload)
        assert response.status_code == 409
        assert "CONVERSION_CANCELED" in response.text
    assert attempts == [True]
    items = await client.get(f"/api/conversations/{upload['target_conversation_id']}/artifacts")
    assert not any(item["display_name"] == "안내.docx" for item in items.json())
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT


@pytest.mark.asyncio
async def test_conversion_queue_deadline(client, upload, monkeypatch):
    import asyncio

    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    monkeypatch.setattr(conversions, "CONVERSION_SECONDS", 0.01, raising=False)

    async def queued(*args, **kwargs):
        await asyncio.sleep(0.1)
        return b"invalid"

    monkeypatch.setattr(conversions, "build", queued)
    response = await client.post(PATH, json=upload)
    assert response.status_code == 503 and "CONVERSION_TIMEOUT" in response.text


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE")),
    reason="Requires both engines",
)
async def test_simple_form_word_copy(upload, client, monkeypatch):
    from app.services.artifacts import hangul_word

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_word_import_enabled", False)
    doc = await client.post(
        "/api/documents/generate-hwpx",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "title": "접수 대장",
            "paragraphs": ["12월 18일"],
            "headers": ["담당자", "건수"],
            "rows": [["김하늘", "120"], ["김하늘", ""]],
            "request_id": str(uuid.uuid4()),
        },
    )
    assert doc.status_code == 201
    source = doc.json()
    body = {
        **upload,
        "source": "artifact",
        "source_id": source["artifact_id"],
        "source_version_id": source["version_id"],
        "source_sha256": source["sha256"],
    }
    assert (await client.post(PATH, json=body)).status_code == 422
    monkeypatch.setattr(settings, "document_word_import_enabled", True)
    assert conversions.targets("hwpx") == ["hwp", "docx"]

    def download(row):
        return "/api/artifacts/" + row["artifact_id"] + "/download"

    base = (await client.get(download(source))).content
    result = await client.post(PATH, json=body)
    assert result.status_code == 201, result.text
    assert (await client.post(PATH, json=body)).json() == result.json()
    assert source["artifact_id"] != result.json()["artifact_id"]
    assert base == (await client.get(download(source))).content
    data = (await client.get(download(result.json()))).content
    root, pictures = hangul_word.form(base)
    assert not pictures
    hangul_word.compare(root, data)
    cells = root.findall(".//{*}tc")
    assert len(cells) == 6
    cells[-1].findall(".//{*}t")[0].text = "누락된 값"
    with pytest.raises(ValueError, match="content changed"):
        hangul_word.compare(root, data)


@pytest.mark.parametrize(
    "markup",
    [
        "<pageNum/>",
        "<pic/>",
        '<cellSpan rowSpan="1" colSpan="2"/>',
        '<p pageBreak="1"/>',
        "<tbl/><tbl/>",
    ],
)
def test_word_import_rejects_unverified_layout(monkeypatch, markup):
    from defusedxml import ElementTree

    from app.services.artifacts import hangul_word

    root = ElementTree.fromstring(f"<sec>{markup}</sec>")
    monkeypatch.setattr(hangul_word.hangul, "section", lambda data: (root, {}))
    with pytest.raises(ValueError, match="Unsupported form"):
        hangul_word.form(b"form")


def test_word_import_rejects_moving_text_between_cells(monkeypatch):
    from defusedxml import ElementTree

    from app.services.artifacts import hangul_word

    def form(a, b):
        return f"<tbl><tr><tc><t>{a}</t></tc><tc><t>{b}</t></tc></tr></tbl>"

    source = ElementTree.fromstring(f"<sec>{form('12', '34')}</sec>")
    parts = {"word/document.xml": f"<doc>{form('1', '234')}</doc>".encode()}
    monkeypatch.setattr(hangul_word.office_checks, "check_office", lambda raw, ext: parts)
    with pytest.raises(ValueError, match="Converted content changed"):
        hangul_word.compare(source, b"word")


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE")),
    reason="Requires both engines",
)
async def test_word_report_print_area_and_broken_relationship(upload, client, monkeypatch):
    import base64

    from PIL import Image

    from app.services.artifacts import word_hangul

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_hangul_import_enabled", False)
    assert conversions.targets("docx") == []
    if os.getenv("TEST_HANGUL_IMPORT") == "disabled":
        with pytest.raises(HTTPException, match="UNSUPPORTED_CONVERSION"):
            await conversions.build_with_deadline("docx", b"legacy", {}, "hwpx")
        return
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    assert conversions.targets("docx") == ["hwpx"]
    buf = io.BytesIO()
    Image.new("RGB", (1200, 600), "green").save(buf, "PNG")
    png = buf.getvalue()
    data = await conversions.build(
        "md",
        TEXT + b"\n![report](assets/report.png)",
        {"assets/report.png": "data:image/png;base64," + base64.b64encode(png).decode()},
    )
    fragment, source, image = word_hangul.fragment(data)
    assert b'width="550" height="275"' in fragment
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_FAILED"):
        await conversions.document_engine.run(
            "convert",
            "docx",
            "hwpx",
            fragment.replace(b'"550"', b'"1200"').replace(b'"275"', b'"600"'),
        )

    async def convert(doc):
        row = await client.post(
            "/api/uploads", files={"file": ("출고.docx", doc, conversions.MIMES["docx"])}
        )
        assert row.status_code == 201
        body = {
            **upload,
            "target_format": "hwpx",
            "source_id": row.json()["id"],
            "source_sha256": hashlib.sha256(doc).hexdigest(),
            "request_id": str(uuid.uuid4()),
        }
        result = await client.post(PATH, json=body)
        assert (await client.get("/api/uploads/" + body["source_id"])).content == doc
        return result, body

    missing = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as old, ZipFile(missing, "w") as new:
        for part in old.namelist():
            if not part.startswith("word/media/"):
                new.writestr(part, old.read(part))
    broken, _ = await convert(missing.getvalue())
    assert broken.status_code == 422 and "CONVERSION_LOSS" in broken.text
    result, body = await convert(data)
    assert result.status_code == 201, result.text
    assert result.json()["version_number"] == 1
    assert (await client.post(PATH, json=body)).json() == result.json()
    output = (
        await client.get("/api/artifacts/" + result.json()["artifact_id"] + "/download")
    ).content
    word_hangul.verify(source, image, output)
    with ZipFile(io.BytesIO(output)) as archive:
        assert archive.read("BinData/image1.png") == png
        xml = archive.read("Contents/section0.xml")
        assert xml.count(b"<hp:tbl ") == 1 and xml.count(b"<hp:pic ") == 1
        assert b'width="41250"' in xml and b'height="20625"' in xml
    with pytest.raises(ValueError, match="Content changed"):
        word_hangul.verify(source, None, output)


@pytest.mark.parametrize(
    "extra",
    ["<w:hyperlink/>", "<w:fldChar/>", "<w:drawing/>", "<w:gridSpan/>", "<w:del/>", "<w:vanish/>"],
)
def test_word_report_never_omits_unsupported_content(monkeypatch, extra):
    from app.services.artifacts import word_hangul

    def source(data, ext):
        return {
            "word/document.xml": (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>&lt;img src="remote"&gt;</w:t>'
                + data.decode()
                + "</w:r></w:p></w:body></w:document>"
            ).encode()
        }

    monkeypatch.setattr(word_hangul.office_checks, "check_office", source)
    assert word_hangul.fragment(b"")[0] == b"<p>&lt;img src=&quot;remote&quot;&gt;</p>"
    with pytest.raises(ValueError, match="Unsupported"):
        word_hangul.fragment(extra.encode())


@pytest.mark.asyncio
async def test_hangul_pdf_requires_qualified_worker(monkeypatch):
    monkeypatch.setattr(conversions.document_engine, "enabled", lambda key: key != "print")
    monkeypatch.setattr(settings, "document_hangul_pdf_enabled", False)
    for ext in ["hwpx", "hwp"]:
        assert "pdf" not in conversions.targets(ext)
        with pytest.raises(HTTPException, match="UNSUPPORTED_CONVERSION"):
            await conversions.build_with_deadline(ext, b"source", {}, "pdf")
    monkeypatch.setattr(settings, "document_hangul_pdf_enabled", True)
    for ext in ["hwpx", "hwp"]:
        assert "pdf" in conversions.targets(ext)
    assert "pdf" not in conversions.targets("docx")
    with pytest.raises(HTTPException, match="DOCUMENT_TOO_LARGE"):
        await conversions.build_with_deadline("hwpx", bytes(20 * 1024**2 + 1), {}, "pdf")


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("TEST_HANGUL_PDF") != "enabled", reason="Requires Hangul PDF worker")
async def test_searchable_hangul_output(upload, client, monkeypatch):
    import pypdfium2 as pdf

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_hangul_pdf_enabled", True)
    created = await client.post(
        "/api/documents/generate-hwpx",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "request_id": str(uuid.uuid4()),
            "title": "접수 대장",
            "paragraphs": ["12월 18일"],
            "headers": ["담당자", "건수"],
            "rows": [["김하늘", "120"], ["박지수", "121"], ["합계", "241"]],
        },
    )
    assert created.status_code == 201, created.text
    source = created.json()
    request = {
        **upload,
        "source": "artifact",
        "source_id": source["artifact_id"],
        "source_version_id": source["version_id"],
        "source_sha256": source["sha256"],
        "target_format": "pdf",
    }

    async def download(row):
        return (await client.get("/api/artifacts/" + row["artifact_id"] + "/download")).content

    original = await download(source)
    response = await client.post(PATH, json=request)
    assert response.status_code == 201, response.text
    assert (await client.post(PATH, json=request)).json() == response.json()
    assert (await download(source)) == original
    assert (
        response.json()["version_number"] == 1
        and source["artifact_id"] != response.json()["artifact_id"]
    )
    result = await download(response.json())

    def read(data):
        doc = pdf.PdfDocument(data)
        return ["".join(page.get_textpage().get_text_bounded().split()) for page in doc]

    expected = ["접수대장12월18일담당자건수김하늘120박지수121합계241"]
    assert read(result) == expected
    legacy = await conversions.build_with_deadline("hwpx", original, {}, "hwp")
    assert read(await conversions.build_with_deadline("hwp", legacy, {}, "pdf")) == expected

    def change(fn):
        out = io.BytesIO()
        with ZipFile(io.BytesIO(original)) as src, ZipFile(out, "w") as dst:
            for part in src.namelist():
                data = src.read(part)
                if part == "Contents/section0.xml":
                    data = fn(data)
                dst.writestr(part, data)
        return out.getvalue()

    def split(data, offset=0):
        offset = data.index(b"<hp:p ", data.index(b"</hp:p>", offset))
        return data[:offset] + data[offset:].replace(b'pageBreak="0"', b'pageBreak="1"', 1)

    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_FAILED"):
        await conversions.build_with_deadline("hwpx", change(split), {}, "pdf")
    two = await conversions.build_with_deadline(
        "hwpx", change(lambda data: split(data, data.index(b"<hp:t>"))), {}, "pdf"
    )
    assert read(two) == ["접수대장", expected[0].removeprefix("접수대장")]
    complex_form = change(lambda d: d.replace(b"</hs:sec>", b"<hp:equation/></hs:sec>"))
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_FAILED"):
        await conversions.build_with_deadline("hwpx", complex_form, {}, "pdf")


@pytest.mark.asyncio
async def test_csv_selection_is_part_of_the_request_and_uses_original_bytes(
    client, upload, monkeypatch
):
    from app.routers import uploads
    from tests.test_document_csv_sheets import workbook

    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "xlsx")
    data = workbook()
    files = {"file": ("주문.xlsx", data, conversions.MIMES["xlsx"])}
    monkeypatch.setattr(settings, "document_parse_formats", "xlsx")
    monkeypatch.setattr(uploads, "worker_available", lambda: False)
    assert (await client.post("/api/uploads", files=files)).status_code == 422
    monkeypatch.setattr(uploads, "worker_available", lambda: True)
    file = await client.post("/api/uploads", files=files)
    assert file.status_code == 201, file.text
    base = {
        **upload,
        "source_id": file.json()["id"],
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "target_format": "csv",
    }
    assert (await client.post(PATH, json=base)).status_code == 422
    selected = {**base, "sheet_name": "발주"}
    saved = await client.post(PATH, json=selected)
    assert saved.status_code == 201, saved.text
    assert (await client.post(PATH, json=selected)).json() == saved.json()
    assert (await client.post(PATH, json={**base, "sheet_name": "첫 장"})).status_code == 409
    result = await client.get("/api/artifacts/" + saved.json()["artifact_id"] + "/download")
    assert result.content.decode("utf-8-sig") == "00123,120\r\n"
    assert (await client.get("/api/uploads/" + file.json()["id"])).content == data


def test_markdown_table_keeps_empty_cell_position():
    raw = "| 번호 | 담당 | 검토 |\n| --- | --- | --- |\n| 00123 | **김하늘** | |".encode()
    _, assets, text, tables = conversions.markdown(raw, {})

    def document(row):
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            grid = [["번호", "담당", "검토"], row]
            cells = "".join(
                "<tr>" + "".join(f"<tc><p><t>{v}</t></p></tc>" for v in r) + "</tr>" for r in grid
            )
            z.writestr("word/document.xml", f"<body><tbl>{cells}</tbl></body>")
        return buf.getvalue()

    conversions.check_word(document(["00123", "김하늘", ""]), assets, text, tables)
    with pytest.raises(ValueError, match="table"):
        conversions.check_word(document(["00123", "", "김하늘"]), assets, text, tables)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE"))
    or os.getenv("TEST_HANGUL_IMPORT") == "disabled",
    reason="Requires both importers",
)
async def test_chain_conversions_preserve_fields_without_intermediate_artifacts(
    upload, client, monkeypatch
):
    from app.services.artifacts import hangul, hangul_word

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    for flag in ("document_word_import_enabled", "document_hangul_import_enabled"):
        monkeypatch.setattr(settings, flag, False)
    assert "hwpx" not in conversions.targets("md")
    assert "docx" not in conversions.targets("hwp")
    monkeypatch.setattr(settings, "document_word_import_enabled", True)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    assert "hwpx" in conversions.targets("markdown")
    for source, target in [("md", "hwpx"), ("hwp", "docx")]:
        pin = conversions.engine_id(source, target)
        assert settings.document_engine_image in pin and settings.document_hangul_image in pin
    body = {**upload, "target_format": "hwpx"}
    result = await client.post(PATH, json=body)
    assert result.status_code == 201, result.text

    async def download(item):
        return (await client.get("/api/artifacts/" + item["artifact_id"] + "/download")).content

    data = await download(result.json())
    root, _ = hangul.section(data)
    assert "부산" in "".join(root.itertext())
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT
    hwp = await conversions.build("hwpx", data, {})
    legacy = await client.post(
        "/api/uploads", files={"file": ("지역.hwp", hwp, "application/x-hwp")}
    )
    assert legacy.status_code == 201, legacy.text
    req = {
        **upload,
        "request_id": str(uuid.uuid4()),
        "source_id": legacy.json()["id"],
        "source_sha256": hashlib.sha256(hwp).hexdigest(),
    }
    doc = await client.post(PATH, json=req)
    assert doc.status_code == 201, doc.text
    assert (await client.post(PATH, json=req)).json() == doc.json()
    word = await download(doc.json())
    hangul_word.compare(root, word)
    assert (await client.get("/api/uploads/" + legacy.json()["id"])).content == hwp


def report_package(data, part, change):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as original, ZipFile(out, "w") as result:
        for name in original.namelist():
            raw = original.read(name)
            if name == part:
                before = raw
                raw = change(raw)
                assert before != raw
            result.writestr(name, raw)
    return out.getvalue()


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE"))
    or os.getenv("TEST_HANGUL_IMPORT") == "disabled",
    reason="Requires both importers",
)
async def test_report_keeps_pictures_in_order_through_both_importers(upload, client, monkeypatch):
    import base64
    import re

    from PIL import Image

    from app.services.artifacts import hangul_word, word_hangul

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_word_import_enabled", True)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", True)
    resources = {}
    md = "# 지역별 집계\n\n"
    for n, region in enumerate(["서울", "대전"], 1):
        img = io.BytesIO()
        Image.new("RGB", (320, 55), "blue" if n == 1 else "green").save(img, "PNG")
        resources[f"assets/{n}.png"] = (
            "data:image/png;base64," + base64.b64encode(img.getvalue()).decode()
        )
        md += (
            f"## {region}\n\n|지역|담당|\n|---|---|\n|{region}|김하늘|\n\n"
            f"![확인](assets/{n}.png)\n\n확인 {n}\n\n"
        )
    doc = await conversions.build("md", md.encode(), resources)

    def swap_refs(raw):
        a, b = re.findall(rb'r:embed="(\w+)"', raw)
        return raw.replace(a, b"TEMP").replace(b, a).replace(b"TEMP", b)

    _, assets, words, tables = conversions.markdown(md.encode(), resources)
    with pytest.raises(ValueError, match="Image changed"):
        conversions.check_word(
            report_package(doc, "word/document.xml", swap_refs), assets, words, tables
        )
    data = await conversions.build_with_deadline("docx", doc, {}, "hwpx")
    with ZipFile(io.BytesIO(data)) as z:
        part = "Contents/section0.xml"
        xml = z.read(part)
        assert xml.count(b"<hp:tbl ") == xml.count(b"<hp:pic ") == 2
        assert (
            xml.index("서울".encode())
            < xml.index(b"image1")
            < xml.index("대전".encode())
            < xml.index(b"image2")
        )
        for i, value in enumerate(resources.values(), 1):
            assert z.read(f"BinData/image{i}.png") == base64.b64decode(value.split(",")[1])
    _, root, images = word_hangul.fragment(doc)
    for before, after in [
        (b"image1", b"image2"),
        (b'right="24000"', b'right="17000"'),
        (b'width="24000"', b'width="12345"'),
        (b'vertsize="4125"', b'vertsize="1000"'),
        (b'textheight="4125"', b'textheight="1000"'),
    ]:
        with pytest.raises(ValueError, match="picture|image|Content"):
            word_hangul.verify(
                root,
                images,
                report_package(data, part, lambda raw, a=before, b=after: raw.replace(a, b)),
            )

    with pytest.raises(ValueError, match="content changed at table cell"):
        word_hangul.verify(
            root,
            images,
            report_package(data, part, lambda raw: raw.replace(b'colAddr="0"', b'colAddr="1"', 1)),
        )

    def swap(raw):
        return (
            raw.replace(b"image1", b"tmp").replace(b"image2", b"image1").replace(b"tmp", b"image2")
        )

    with pytest.raises(ValueError, match="picture|Content"):
        word_hangul.verify(root, images, report_package(data, part, swap))
    legacy = await conversions.build("hwpx", data, {})
    for ext, content in [("hwpx", data), ("hwp", legacy)]:
        output = await conversions.build_with_deadline(ext, content, {}, "docx")
        _, new_root, restored = word_hangul.fragment(output)
        assert images == restored
        word_hangul.verify(new_root, restored, data)

        changed = report_package(output, "word/document.xml", swap_refs)
        with pytest.raises(ValueError, match="picture|content changed"):
            hangul_word.compare(hangul_word.form(data)[0], changed, images)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (os.getenv("TEST_DOCUMENT_ENGINE_IMAGE") and os.getenv("TEST_HANGUL_IMAGE")),
    reason="Requires both engines",
)
async def test_centered_page_number_survives_form_conversion(upload, client, monkeypatch):
    from app.services.artifacts import hangul_word, office_checks

    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_word_import_enabled", True)
    created = await client.post(
        "/api/documents/generate-hwpx",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "title": "신청서",
            "paragraphs": ["담당자 김하늘", "지역 서울", "확인일 12월 21일", "검토자 서명란 (인)"],
            "request_id": str(uuid.uuid4()),
        },
    )
    assert created.status_code == 201
    doc = (
        await client.get("/api/artifacts/" + created.json()["artifact_id"] + "/download")
    ).content
    marker = b'<hp:ctrl><hp:pageNum pos="BOTTOM_CENTER" formatType="DIGIT" sideChar="-"/></hp:ctrl>'
    part = "Contents/section0.xml"
    numbered = report_package(
        doc, part, lambda source: source.replace(b"</hp:secPr>", b"</hp:secPr>" + marker, 1)
    )
    src, images = hangul_word.form(numbered)
    result = await conversions.build_with_deadline("hwpx", numbered, {}, "docx")
    parts = office_checks.check_office(result, "docx")
    assert b" PAGE " in parts["word/footer1.xml"]
    for key, before, after in [
        ("word/footer1.xml", b" PAGE ", b" NUMPAGES "),
        ("word/footer1.xml", b'w:val="center"', b'w:val="left"'),
        ("word/footer1.xml", b'fldCharType="end"', b'fldCharType="begin"'),
        ("word/document.xml", b"footerReference", b"headerReference"),
    ]:
        changed = report_package(result, key, lambda raw, a=before, b=after: raw.replace(a, b))
        with pytest.raises(ValueError, match="page number"):
            hangul_word.compare(src, changed, images)
    for wrong in [
        marker + marker,
        marker.replace(b"DIGIT", b"ROMAN_SMALL"),
        marker.replace(b"BOTTOM_CENTER", b"TOP_LEFT"),
    ]:
        with pytest.raises(ValueError, match="Unsupported form"):
            hangul_word.form(
                report_package(numbered, part, lambda raw, v=wrong: raw.replace(marker, v))
            )


@pytest.mark.asyncio
async def test_pdf_needs_both_images_and_preserves_default_routes(monkeypatch):
    from app.services.artifacts import document_engine, printed_documents

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_hangul_import_enabled", False)
    monkeypatch.setattr(document_engine.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "a" * 64)
    monkeypatch.setattr(settings, "document_hangul_image", "")
    printer = "sha256:" + "b" * 64
    audit = "sha256:" + "c" * 64
    monkeypatch.setattr(settings, "document_print_image", printer)
    assert not conversions.targets("pptx")
    assert conversions.targets("md") == ["docx"]
    monkeypatch.setattr(settings, "document_hangul_image", audit)
    for ext in ("pptx", "html", "docx", "xlsx", "md", "markdown"):
        assert "pdf" in conversions.targets(ext)
        assert conversions.engine_id(ext, "pdf") == printer + "+" + audit
    assert conversions.targets("xlsx") == ["csv", "pdf"]
    assert conversions.targets("markdown") == ["docx", "pdf"]
    assert conversions.targets("pdf") == ["md"]
    assert conversions.targets("docx") == ["pdf"]

    async def render(ext, data, resources):
        assert (ext, data, resources) == ("html", b"report", {})
        return b"report PDF"

    monkeypatch.setattr(printed_documents, "export", render)
    assert await conversions.build_with_deadline("html", b"report", {}, "pdf") == b"report PDF"
    monkeypatch.setattr(settings, "document_print_image", "disabled")
    assert not conversions.targets("html")
    assert conversions.targets("xlsx") == ["csv"]
