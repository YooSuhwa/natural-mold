import io
import os
import uuid
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import settings
from app.services.artifacts import document_engine, office_checks, office_generation
from tests.artifact_test_helpers import assert_application, seed_artifact_conversation

PATH = "/api/documents/generate-office"
SPECS = [
    {"kind": "docx", "paragraphs": ["서울 120건", "확인일 12월 18일"]},
    {
        "kind": "pptx",
        "slides": [
            {"title": "서울", "lines": ["120건", "12월 18일"]},
            {"title": "대전", "lines": ["85건"]},
            {"title": "부산", "lines": ["36건"]},
        ],
    },
    {
        "kind": "xlsx",
        "sheet": "출고",
        "rows": [
            ["지역", "출고", "단가", "매출"],
            ["서울", 120, 1000, {"formula": "B2*C2"}],
            ["대전", 85, 1000, {"formula": "B3*C3"}],
            ["부산", 36, 1000, {"formula": "B4*C4"}],
            ["합계", {"formula": "SUM(B2:B4)"}, None, {"formula": "SUM(D2:D4)"}],
        ],
    },
    {
        "kind": "docx",
        "paragraphs": ["신청 내역"],
        "table": {
            "headers": ["코드", "담당", "확인일"],
            "rows": [["00123", "김하늘", ""], ["00124", "", "12월 21일"]],
        },
    },
    {
        "kind": "docx",
        "paragraphs": ["서울 출고", "대전 출고", "검토 완료"],
        "tables": [
            {"after_paragraph": 1, "headers": ["코드", "담당"], "rows": [["00123", ""]]},
            {"after_paragraph": 2, "headers": ["지역", "수량"], "rows": [["대전", "85"]]},
        ],
    },
]


@pytest.mark.asyncio
async def test_word_table_preserves_cells_and_legacy_request(request_body):
    original = office_generation.OfficeRequest.model_validate(request_body)
    assert original.document.model_dump() == SPECS[0]
    data = {**request_body, "document": SPECS[3]}
    request = office_generation.OfficeRequest.model_validate(data)
    source, payload = office_generation.prepare(request)
    assert source == "md"
    assert "| 00123 | 김하늘 |  |" in payload.decode()
    for row in [["하나"], ["1", "2", "3", "4"], ["1", "a|b", "3"], ["1", "[a](x)", "3"]]:
        with pytest.raises(ValueError, match="table"):
            office_generation.Word.model_validate(
                {**SPECS[3], "table": {"headers": ["A", "B", "C"], "rows": [row]}}
            )


@pytest.mark.asyncio
async def test_word_sections_keep_positions_and_do_not_change_legacy_requests(request_body):
    import json

    from app.services import verified_skill

    doc = SPECS[4]
    req = office_generation.OfficeRequest.model_validate({**request_body, "document": doc})
    _, raw = office_generation.prepare(req)
    blocks = raw.decode().split("\n\n")
    assert blocks[1::2] == doc["paragraphs"]
    assert "| 00123 |  |" in blocks[2] and "| 대전 | 85 |" in blocks[4]
    draft = json.dumps({"title": req.title, "document": doc})
    assert verified_skill.parse(draft)[1].model_dump()["document"] == doc
    assert office_generation.Word.model_validate(SPECS[3]).model_dump() == SPECS[3]
    a, b = doc["tables"]
    for tables in (
        [],
        [b, a],
        [b, b],
        [dict(a, after_paragraph=4)],
        [dict(a, after_paragraph=True)],
    ):
        with pytest.raises(ValidationError):
            office_generation.Word.model_validate({**doc, "tables": tables})
    with pytest.raises(ValidationError, match="at most 8"):
        office_generation.Word.model_validate(
            {
                **doc,
                "paragraphs": ["자료"] * 9,
                "tables": [dict(a, after_paragraph=i) for i in range(1, 10)],
            }
        )
    with pytest.raises(ValidationError, match="one table per paragraph"):
        office_generation.Word.model_validate({**doc, "table": SPECS[3]["table"]})


def book(chart="130", total="251", second="900"):
    data = io.BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<workbook><sheet name="Sheet"/></workbook>')
        z.writestr(
            "xl/worksheets/sheet1.xml",
            f'<rows><c r="B2"><v>130</v></c><c r="B3"><v>121</v></c>'
            f'<c r="C3"><v>900</v></c><c r="B4"><f>SUM(B2:B3)</f><v>{total}</v></c></rows>',
        )
        series = "".join(
            f"<ser><val><numRef><f>Sheet!${col}${row}:${col}${row}</f>"
            f'<numCache><pt idx="0"><v>{v}</v></pt></numCache></numRef></val></ser>'
            for col, row, v in [("B", 2, chart), ("C", 3, second)]
        )
        z.writestr("xl/charts/chart1.xml", f"<chart>{series}</chart>")
    return data.getvalue()


@pytest.mark.parametrize(
    "bad", [{"chart": "120"}, {"second": "1000"}, {"total": "241"}, {"total": ""}]
)
def test_independent_chart_and_formula_gate(bad):
    office_checks.check_office(book(), "xlsx")
    with pytest.raises(ValueError, match="Stale|Invalid Office"):
        office_checks.check_office(book(**bad), "xlsx")


@pytest.fixture
async def request_body(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, _ = await seed_artifact_conversation()
    return {
        "target_conversation_id": str(cid),
        "request_id": str(uuid.uuid4()),
        "title": "출고 실적",
        "document": SPECS[0],
    }


@pytest.mark.asyncio
async def test_block_bad_outputs(client, request_body, monkeypatch):
    calls = []

    async def invalid(*args):
        calls.append(args)
        return book()

    monkeypatch.setattr(document_engine, "run", invalid)
    assert (
        await client.post(PATH, json={**request_body, "target_conversation_id": str(uuid.uuid4())})
    ).status_code == 404
    assert (
        await client.post(PATH, json={**request_body, "document": {**SPECS[2], "rows": [["=1+1"]]}})
    ).status_code == 422
    assert not calls
    assert (await client.post(PATH, json=request_body)).status_code == 422
    assert len(calls) == 1
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await client.post(PATH, json=request_body)).status_code == 503


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.parametrize("spec", SPECS)
@pytest.mark.asyncio
async def test_real_generation(client, request_body, monkeypatch, spec):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    body = {**request_body, "document": spec}
    response = await client.post(PATH, json=body)
    assert response.status_code == 201, response.text
    result = response.json()
    data = (await client.get(f"/api/artifacts/{result['artifact_id']}/download")).content
    office_checks.check_office(data, spec["kind"])
    assert_application(data)
    assert result["version_number"] == 1
    repeat = await client.post(PATH, json=body)
    assert repeat.status_code == 200 and repeat.json() == result
    assert (await client.post(PATH, json={**body, "title": "다른 문서"})).status_code == 409
    if spec.get("tables"):
        import json

        from app.services import verified_skill

        check = {"title": body["title"], "document": spec}
        verified_skill.check(data, body["title"] + ".docx", json.dumps(check))
        a, b = spec["tables"]
        moved = {**spec, "tables": [a, dict(b, after_paragraph=3)]}
        with pytest.raises(ValueError, match="Word content mismatch"):
            verified_skill.check(
                data, body["title"] + ".docx", json.dumps({**check, "document": moved})
            )
        assert (await client.post(PATH, json={**body, "document": moved})).status_code == 409
    if spec.get("table"):
        body["document"] = {
            **spec,
            "table": {
                **spec["table"],
                "rows": [["00123", "", "김하늘"], ["00124", "", "12월 21일"]],
            },
        }
        with pytest.raises(ValueError, match="table"):
            office_generation.verify(office_generation.OfficeRequest.model_validate(body), data)
    if spec["kind"] == "docx":
        with pytest.raises(HTTPException, match="DOCUMENT_RENDERER_UNAVAILABLE"):
            await document_engine.run("convert", "docx", "pdf", data)


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.parametrize(
    ("spec", "original", "replacement"),
    [
        (SPECS[0], "확인일 12월 18일", "확인일 12월 21일"),
        (SPECS[1], "12월 18일", "12월 21일"),
        (SPECS[2], "120", "130"),
    ],
)
@pytest.mark.asyncio
async def test_real_structured_edit(client, request_body, monkeypatch, spec, original, replacement):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    result = (await client.post(PATH, json={**request_body, "document": spec})).json()
    url = f"/api/artifacts/{result['artifact_id']}"
    response = await client.get(url + "/edit-fields", params={"version_id": result["version_id"]})
    assert response.status_code == 200, response.text
    slot = next(f for f in response.json()["fields"] if f["value"] == original)
    req = {
        "request_id": str(uuid.uuid4()),
        "base_sha256": result["sha256"],
        "base_version_id": result["version_id"],
        "changes": [{"index": slot["index"], "before": original, "after": replacement}],
    }
    proposed = await client.post(url + "/field-proposals", json=req)
    assert proposed.status_code == 202, proposed.text
    row = proposed.json()
    confirmation = {k: row[k] for k in ("base_version_id", "request_id", "digest")}
    endpoint = url + f"/proposals/{row['proposal_id']}/commit"
    alternate = os.getenv("TEST_PREVIOUS_OFFICE_IMAGE")
    if alternate and alternate != settings.document_engine_image:
        original_bytes = (await client.get(url + "/download")).content
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_engine_image", alternate)
            conflict = await client.post(endpoint, json=confirmation)
            assert conflict.status_code == 409 and "ENGINE_CHANGED" in conflict.text
            assert (await client.get(url + "/download")).content == original_bytes
            replay = await client.post(PATH, json={**request_body, "document": spec})
            assert replay.status_code == 200 and replay.json() == result
    commit = await client.post(endpoint, json=confirmation)
    assert commit.status_code == 201, commit.text
    assert commit.json()["version_number"] == 2
    if alternate and alternate != settings.document_engine_image:
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_engine_image", alternate)
            retry = await client.post(endpoint, json=confirmation)
            assert retry.status_code == 200 and retry.json() == commit.json()
    fresh = await client.get(
        url + "/edit-fields", params={"version_id": commit.json()["version_id"]}
    )
    assert fresh.json()["fields"] == [
        {**f, "value": replacement} if f == slot else f for f in response.json()["fields"]
    ]
    data = (await client.get(url + "/download")).content
    assert_application(data)
    if spec["kind"] == "xlsx":
        _, numbers, _ = office_checks.sheet_values(office_checks.check_office(data, "xlsx"))
        assert (numbers["B5"], numbers["D5"]) == ("251", "251000")


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.asyncio
async def test_engine_interruption_and_retry_publish_only_one_first_version(
    client, request_body, monkeypatch
):
    import asyncio
    from unittest.mock import AsyncMock

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    with monkeypatch.context() as unavailable:
        unavailable.setattr(
            asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("worker unavailable"))
        )
        interrupted = await client.post(PATH, json=request_body)
    assert interrupted.status_code == 503
    original = asyncio.create_subprocess_exec

    async def change_after_exit(*args, **kwargs):
        process = await original(*args, **kwargs)
        wait = process.wait

        async def replaced():
            code = await wait()
            monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "c" * 64)
            return code

        monkeypatch.setattr(process, "wait", replaced)
        return process

    with monkeypatch.context() as swapped:
        swapped.setattr(asyncio, "create_subprocess_exec", change_after_exit)
        failed = await client.post(PATH, json=request_body)
    assert failed.status_code == 503
    assert "DOCUMENT_ENGINE_CHANGED" in failed.text
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    retry = await client.post(PATH, json=request_body)
    assert retry.status_code == 201 and retry.json()["version_number"] == 1
    replay = await client.post(PATH, json=request_body)
    assert replay.status_code == 200 and replay.json() == retry.json()


def with_chart(count=2):
    return {**SPECS[2], "chart": {"title": "출고 현황", "series": count, "end_row": 4}}


@pytest.mark.asyncio
async def test_sheet_chart_is_optional_and_preserves_saved_request_hash(
    client, request_body, monkeypatch
):
    import json

    from app.services.artifacts.office_generation import OfficeRequest

    plain = {**request_body, "document": SPECS[2]}
    assert OfficeRequest.model_validate(plain).model_dump_json() == json.dumps(
        plain, ensure_ascii=False, separators=(",", ":")
    )
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", False)
    assert (await client.post(PATH, json={**plain, "document": with_chart()})).status_code == 503
    for bad in [with_chart(3), {**with_chart(), "rows": SPECS[2]["rows"][:2]}]:
        assert (await client.post(PATH, json={**plain, "document": bad})).status_code == 422


@pytest.mark.skipif(os.getenv("TEST_SHEET_CHARTS") != "enabled", reason="Requires chart worker")
@pytest.mark.parametrize(("count", "expected"), [(1, "251000"), (2, "242500")])
@pytest.mark.asyncio
async def test_generate_printable_chart_and_reopen_after_edit(
    client, request_body, monkeypatch, count, expected
):
    from app.services.artifacts import office_fields

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_sheet_charts_enabled", True)
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    request = {**request_body, "document": with_chart(count)}
    response = await client.post(PATH, json=request)
    assert response.status_code == 201, response.text
    output = response.json()
    data = (await client.get("/api/artifacts/" + output["artifact_id"] + "/download")).content
    edits = [
        {"address": "B2", "before": "120", "after": "130"},
        {"address": "C3", "before": "1000", "after": "900"},
    ][:count]
    change = await document_engine.run("edit", "xlsx", "xlsx", data, changes=edits)
    verified = office_fields.verify_sheet(data, change, edits)
    parts = office_checks.check_office(verified, "xlsx")
    _, values, formulas = office_checks.sheet_values(parts)
    assert values["D5"] == expected and values["B5"] == "251" and len(formulas) == 5
    from app.services.artifacts import office_generation

    sheet = office_generation.Sheet.model_validate(request["document"])
    assert sheet.chart is not None
    office_generation.verify_chart(parts, sheet, sheet.chart)
    for path, old, new in [
        ("xl/workbook.xml", b"$H$26", b"$F$26"),
        ("xl/drawings/drawing1.xml", b"<xdr:col>7", b"<xdr:col>12"),
        ("xl/drawings/_rels/drawing1.xml.rels", b"rId1", b"rId2"),
    ]:
        assert old in parts[path]
        with pytest.raises(ValueError, match="Print area|Chart exceeds|Detached"):
            office_generation.verify_chart(
                {**parts, path: parts[path].replace(old, new)}, sheet, sheet.chart
            )
    assert b"<c:v>130</c:v>" in parts["xl/charts/chart1.xml"]
    if count == 2:
        assert b"<c:v>900</c:v>" in parts["xl/charts/chart1.xml"]
    assert (await client.post(PATH, json=request)).json() == output


@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
@pytest.mark.asyncio
async def test_repair_only_misplaced_slide_boxes(request_body, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    request = office_generation.OfficeRequest.model_validate({**request_body, "document": SPECS[1]})
    data = await office_generation.build_document(request)
    original = office_checks.check_office(data, "pptx")
    path = "ppt/slides/slide2.xml"

    def change(source, replacement):
        assert source in original[path]
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            for key, raw in original.items():
                z.writestr(key, raw.replace(source, replacement) if key == path else raw)
        return buf.getvalue()

    from unittest.mock import AsyncMock

    for y in [b"428625", b"6858000"]:
        bad = change(b'y="1123950"', b'y="' + y + b'"')
        with pytest.raises(ValueError, match="layout"):
            office_generation.verify(request, bad)
        monkeypatch.setattr(document_engine, "run", AsyncMock(return_value=bad))
        fixed = await office_generation.build_document(request)
        assert office_checks.check_office(fixed, "pptx") == original
    wrong_title = change("대전".encode(), "부산".encode())
    monkeypatch.setattr(document_engine, "run", AsyncMock(return_value=wrong_title))
    with pytest.raises(HTTPException, match="DOCUMENT_VALIDATION_FAILED"):
        await office_generation.build_document(request)


def chart_slides():
    slides = [dict(slide) for slide in SPECS[1]["slides"]]
    slides[1]["chart"] = {
        "name": "수량",
        "categories": ["서울", "대전", "부산"],
        "values": [120, 85, 36],
    }
    return {"kind": "pptx", "slides": slides}


@pytest.mark.asyncio
async def test_slide_chart_bounds_and_saved_requests(request_body, monkeypatch):
    assert office_generation.Slides.model_validate(SPECS[1]).model_dump() == SPECS[1]
    doc = chart_slides()
    req = office_generation.OfficeRequest.model_validate({**request_body, "document": doc})
    monkeypatch.setattr(settings, "document_slide_charts_enabled", False)
    with pytest.raises(HTTPException, match="DOCUMENT_ENGINE_UNAVAILABLE"):
        await office_generation.build_document(req)
    item = doc["slides"][1]
    for change in (
        {"values": [1]},
        {"values": [1, True, 3]},
        {"categories": ["서울", "서울", "부산"]},
    ):
        with pytest.raises(ValidationError):
            office_generation.Slide.model_validate({**item, "chart": {**item["chart"], **change}})
    with pytest.raises(ValidationError):
        office_generation.Slide.model_validate({**item, "lines": ["내용", "겹침"]})


@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
@pytest.mark.asyncio
async def test_repair_slide_chart_position_and_reject_stale_data(request_body, monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_slide_charts_enabled", True)
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    request = office_generation.OfficeRequest.model_validate(
        {**request_body, "document": chart_slides()}
    )
    data = await office_generation.build_document(request)
    original = office_checks.check_office(data, "pptx")

    def pack(parts):
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            for k, v in parts.items():
                z.writestr(k, v)
        return buf.getvalue()

    path = "ppt/slides/slide2.xml"
    for position in [b"428625", b"6858000"]:
        bad = pack(
            {**original, path: original[path].replace(b'y="2266950"', b'y="' + position + b'"')}
        )
        with pytest.raises(ValueError, match="layout"):
            office_generation.verify(request, bad)
        monkeypatch.setattr(document_engine, "run", AsyncMock(return_value=bad))
        fixed = await office_generation.build_document(request)
        assert office_checks.check_office(fixed, "pptx") == original
    book = "ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx"
    sheet = "xl/worksheets/sheet1.xml"
    nested = office_checks.read_package(original[book])
    nested[sheet] = nested[sheet].replace(b">120<", b">130<")
    for path, changed in [
        (book, pack(nested)),
        *[
            (k, original[k].replace(a, b))
            for k, a, b in [
                ("ppt/charts/chart1.xml", b">120<", b">130<"),
                ("ppt/charts/chart1.xml", b"$B$4", b"$B$5"),
                ("ppt/slides/_rels/slide2.xml.rels", b'Id="rId2"', b'Id="rId9"'),
            ]
        ],
    ]:
        assert changed != original[path]
        monkeypatch.setattr(
            document_engine, "run", AsyncMock(return_value=pack({**original, path: changed}))
        )
        with pytest.raises(HTTPException, match="DOCUMENT_VALIDATION_FAILED"):
            await office_generation.build_document(request)
