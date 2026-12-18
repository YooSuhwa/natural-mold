import json
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.services.document_studio import chat_draft as drafts


@pytest.mark.asyncio
async def test_chat_authoring_survives_resume_without_writing_or_running_code(tmp_path):
    messages = []
    room = str(uuid4())
    tool = drafts.composer({"xlsx"})

    async def send(**args):
        with drafts.chat(room, messages):
            result = await tool.ainvoke(args)
        if "draft" in result:
            ident = str(uuid4())
            messages.extend(
                [
                    AIMessage(
                        content="", tool_calls=[{"name": tool.name, "id": ident, "args": args}]
                    ),
                    ToolMessage(content=json.dumps(result), name=tool.name, tool_call_id=ident),
                ]
            )
        return result

    a = await send(kind="xlsx", title="출석부", code="total=2")
    assert "command" not in a
    b = await send(base=a["draft"], code="print(total)\nwb.save(os.environ['OUTPUT'])")
    c = await send(base=b["draft"], old="2", code="3")
    assert not list(tmp_path.iterdir())
    with drafts.chat(room, messages):
        source = drafts.prepare("xlsx-studio", c["command"].split()[-1])
        assert source.code == b"total=3\nprint(total)\nwb.save(os.environ['OUTPUT'])"
        assert source.job.review is None
        assert drafts.prepare("xlsx-studio", b["command"].split()[-1]).code.startswith(b"total=2")
        with pytest.raises(ValueError, match="Invalid studio draft"):
            drafts.prepare("hwpx-studio", c["command"].split()[-1])
        assert (
            drafts.prepare("xlsx-studio", c["command"].split()[-1] + "-" + ("f" * 64)).job.review
            == "f" * 64
        )
    with (
        drafts.chat(str(uuid4()), messages),
        pytest.raises(ValueError, match="Invalid studio draft"),
    ):
        drafts.prepare("xlsx-studio", c["command"].split()[-1])
    with drafts.chat(room, messages[:-1]), pytest.raises(ValueError, match="Invalid studio draft"):
        drafts.prepare("xlsx-studio", c["command"].split()[-1])
    assert "error" in await send(base=c["draft"], old="total", code="3")
    assert "error" in await send(kind="pptx", title="권한", code="test")
    assert "error" in await send(base=b["draft"], old="missing", code="x")


def test_absolute_price_forward_share_and_total_are_recomputed():
    from app.services.artifacts import office_checks

    sheet = b"""<sheetData>
    <c r="C4"><v>89000</v></c><c r="C7"><v>74</v></c>
    <c r="D7"><f>$C$4</f><v>89000</v></c><c r="E7"><f>C7*D7</f><v>6586000</v></c>
    <c r="F7"><f>IFERROR(E7/$E$9,0)</f><v>0.5</v></c><c r="E8"><v>6586000</v></c>
    <c r="E9"><f>SUM(E7:E8)</f><v>13172000</v></c></sheetData>"""
    xml = "xl/worksheets/sheet1.xml"
    parts = {"xl/workbook.xml": b'<sheets><sheet name="Train"/></sheets>', xml: sheet}
    assert office_checks.sheet_values(parts)[1]["F7"] == "0.5"
    for bad in (
        sheet.replace(b"0.5", b"0.6"),
        sheet.replace(b"$E$9", b"$F$7"),
        sheet.replace(b"89000", b"90000", 1),
    ):
        with pytest.raises(ValueError, match="Stale formula|cycle"):
            office_checks.sheet_values({**parts, xml: bad})


@pytest.mark.asyncio
async def test_draft_ids_survive_masking_and_incorrect_output_does_not_prompt():
    tool = drafts.composer({"xlsx"})
    with drafts.chat(str(uuid4()), []):
        a = await tool.ainvoke({"kind": "xlsx", "title": "자료", "code": "wb.save(OUTPUT_PATH)"})
        assert "command" not in a
        b = await tool.ainvoke(
            {"kind": "xlsx", "title": "자료", "code": "wb.save(os.environ['OUTPUT'])"}
        )
        assert b["draft"].isalpha()


def test_gateway_quota_and_timeout_have_safe_public_codes():
    import httpx
    import openai

    from app.agent_runtime.ag_ui_v1_outcomes import PUBLIC_RUN_ERROR_CODES
    from app.agent_runtime.run_error_codes import run_error_code

    req = httpx.Request("POST", "https://provider.invalid")
    for status, body, expected in [
        (400, {"type": "budget_exceeded"}, "provider_budget_exceeded"),
        (429, {"error": {"type": "budget_exceeded"}}, "provider_budget_exceeded"),
        (401, {}, "llm_credential_required"),
        (504, {}, "provider_timeout"),
        (400, {"message": "budget_exceeded"}, "stream_error"),
    ]:
        err = openai.APIStatusError(
            "private", response=httpx.Response(status, request=req), body=body
        )
        assert run_error_code(err, "stream_error") == expected
        if expected != "stream_error":
            assert expected in PUBLIC_RUN_ERROR_CODES


def test_only_zero_height_illustrated_cover_footer_is_reflowed():
    from defusedxml import ElementTree

    from app.services.document_studio.authored import reflow_cover

    raw = """<section xmlns="hp"><p><run><t>제목</t></run></p>
    <p><run><t/></run></p><p><run><pic/><t/></run></p>
    <p><run><rect textWrap="IN_FRONT_OF_TEXT"><drawText>
    <subList vertAlign="BOTTOM" textHeight="0">
    <p><run><t>2026. 12.</t></run></p><p><run><t>기획실</t></run></p>
    </subList></drawText><pos treatAsChar="0" vertRelTo="PAPER" allowOverlap="1"/>
    </rect><t/></run></p><p pageBreak="1"><run><t>본문</t></run></p></section>"""
    for extra in ("", "<p><run><tbl/></run></p>", "<p><run><t>설명</t></run></p>"):
        prefix = raw.split('<p pageBreak="1">')[0]
        one_page = ElementTree.fromstring(prefix + extra + "</section>")
        assert reflow_cover(one_page)
        assert one_page[3].find(".//{*}pic") is not None
        assert [t.text for t in one_page.findall(".//{*}t") if t.text][:3] == [
            "제목",
            "2026. 12.",
            "기획실",
        ]
        assert not reflow_cover(one_page)
        if extra:
            assert (
                one_page[4].find(".//{*}tbl") is not None
                or one_page[4].findtext(".//{*}t") == "설명"
            )
    controlled = ElementTree.fromstring(raw.replace("<t/>", "<t><tab/></t>", 1))
    assert reflow_cover(controlled)
    assert controlled.find(".//{*}tab") is not None
    second = ElementTree.fromstring(raw.replace("<p><run><pic/>", '<p pageBreak="1"><run><pic/>'))
    assert not reflow_cover(second)
    root = ElementTree.fromstring(raw)
    assert reflow_cover(root)
    assert [t.text for t in root.findall(".//{*}t") if t.text] == [
        "제목",
        "2026. 12.",
        "기획실",
        "본문",
    ]
    assert root[3].find(".//{*}pic") is not None
    assert not reflow_cover(root)
    for changed in [
        raw.replace("BOTTOM", "TOP"),
        raw.replace("pic", "tbl"),
        raw.replace("기획실", "<ctrl/>"),
        raw.replace("2026. 12.", "주의사항"),
        raw.replace('textHeight="0"', 'textHeight="4500"'),
        raw.replace("</rect><t/>", "</rect><ctrl/>"),
        raw.replace("</rect><t/>", "</rect><t><tab/></t>"),
    ]:
        assert not reflow_cover(ElementTree.fromstring(changed))


def test_illustrated_cover_only_reclaims_a_fixed_empty_leading_gap_when_body_follows():
    from defusedxml import ElementTree

    from app.services.document_studio.authored import reflow_cover

    header = (
        b'<h xmlns="hh"><paraPr id="9">'
        b'<lineSpacing type="FIXED" value="8505" unit="HWPUNIT"/></paraPr></h>'
    )
    raw = """<section xmlns="hp"><p><run><secPr/></run></p>
    <p paraPrIDRef="9"><run><t/></run></p>
    <p><run><t>제목</t></run></p>
    <p><run><pic/><t/></run></p>
    <p><run><rect textWrap="IN_FRONT_OF_TEXT"><drawText>
    <subList vertAlign="BOTTOM" textHeight="0">
    <p><run><t>2026. 12.</t></run></p><p><run><t>기획실</t></run></p>
    </subList></drawText><pos treatAsChar="0" vertRelTo="PAPER" allowOverlap="1"/>
    </rect><t/></run></p>
    <p><run><tbl/></run></p><p><run><t>출처</t></run></p></section>"""
    root = ElementTree.fromstring(raw)
    assert reflow_cover(root, header)
    assert root[1].findtext(".//{*}t") == "제목"
    assert root[-1].findtext(".//{*}t") == "출처"
    assert len(root.findall(".//{*}tbl")) == len(root.findall(".//{*}pic")) == 1
    for section, props in [
        (raw.replace("<t/>", "<t>보존</t>", 1), header),
        (raw.replace("<t/>", "<ctrl/><t/>", 1), header),
        (raw.replace("<t/>", "<t><lineBreak/></t>", 1), header),
        (raw.replace("<p><run><tbl/>", '<p pageBreak="1"><run><tbl/>'), header),
        (raw, header.replace(b"FIXED", b"PERCENT")),
        (raw, header.replace(b"8505", b"500")),
        (raw, None),
    ]:
        sheet = ElementTree.fromstring(section)
        assert reflow_cover(sheet, props)
        assert sheet[1].get("paraPrIDRef") == "9"


@pytest.mark.parametrize("command", ["python -c 'print(1)'", "grep 2027 /runtime/out"])
def test_unsupported_command_is_caught_before_approval(command):
    from app.agent_runtime.studio_turn import draft_failure

    def invoke(value):
        return AIMessage(
            content="",
            tool_calls=[{"name": "execute_in_skill", "args": {"command": value}, "id": "a"}],
        )

    assert draft_failure(invoke(command))
    assert not draft_failure(invoke("python scripts/prepare.py --input draft-hello"))


@pytest.mark.asyncio
async def test_report_catches_missing_values_before_asking_to_run_a_review():
    tool = drafts.composer({"hwpx"})
    room = str(uuid4())
    args = {
        "kind": "hwpx",
        "title": "계획서",
        "code": "holder = b.unsure('○○')\nb.save(os.environ['OUTPUT'])",
    }
    with drafts.chat(room, []):
        first = await tool.ainvoke(args)
    assert "draft" in first and "command" not in first
    assert "미정" in first["next"] and "base" in first["next"]
    messages = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "id": "first", "args": args}]),
        ToolMessage(content=json.dumps(first), name=tool.name, tool_call_id="first"),
    ]
    with drafts.chat(room, messages):
        fixed = await tool.ainvoke(
            {"base": first["draft"], "old": "b.unsure('○○')", "code": "'미정'"}
        )
        assert fixed["command"].endswith(fixed["draft"])
        note = await tool.ainvoke(
            {
                **args,
                "code": "# ○○ 대신 미정\nholder = '미정'\nb.save(os.environ['OUTPUT'])",
            }
        )
        assert "command" in note


@pytest.mark.asyncio
async def test_punctuated_slide_title_keeps_display_text_and_restores_a_safe_file_name():
    room = str(uuid4())
    tool = drafts.composer({"pptx"})
    title = "오르빗 21, 밤을 달리는 열차"
    args = {
        "kind": "pptx",
        "title": title,
        "code": f"title = {title!r}\np.save(os.environ['OUTPUT'])",
    }
    with drafts.chat(room, []):
        first = await tool.ainvoke(args)
    assert first["filename"] == "오르빗 21 밤을 달리는 열차.pptx"
    messages = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "id": "call", "args": args}]),
        ToolMessage(content=json.dumps(first), name=tool.name, tool_call_id="call"),
    ]
    with drafts.chat(room, messages):
        draft = drafts.prepare("pptx-studio", first["command"].split()[-1])
        assert draft.job.title == "오르빗 21 밤을 달리는 열차"
        assert draft.code.decode() == args["code"]
        following = await tool.ainvoke({"base": first["draft"], "title": title, "code": "next = 2"})
        assert "draft" in following
        for unsafe in ("쉼표, ../발표", "쉼표, 다른/발표", "안건; echo 1", "제목\n명령", "A" * 81):
            refusal = await tool.ainvoke({**args, "title": unsafe})
            assert "error" in refusal and "draft" not in refusal


@pytest.mark.asyncio
async def test_hangul_draft_identifies_invalid_chart_calls_before_review_and_accepts_repairs():
    tool = drafts.composer({"hwpx"})
    room = str(uuid4())
    code = (
        "from gosu import Book\nreport = Book()\n"
        "report.colchart(['금'], [[90]], suffix='%',\n"
        "                caption='예약률', source='표 1')\n"
        "report.colchart(['토'], [[92]], caption='예약률')\n"
    )
    args = {"kind": "hwpx", "title": "운행 분석", "code": code}
    with drafts.chat(room, []):
        first = await tool.ainvoke(args)
    assert first.get("draft") and "command" not in first
    for part in ("3", "5", "colchart", "caption", "source", "note", "base"):
        assert part in first["next"]
    messages = [
        AIMessage(content="", tool_calls=[{"name": tool.name, "id": "first", "args": args}]),
        ToolMessage(content=json.dumps(first), name=tool.name, tool_call_id="first"),
    ]
    with drafts.chat(room, messages):
        repaired = await tool.ainvoke(
            {
                "base": first["draft"],
                "old": code,
                "code": "from gosu import Book\nreport = Book()\n"
                "report.caption('요일별 예약률')\n"
                "report.colchart(['금','토'], [[90,92]], suffix='%', note='표 1')\n"
                "report.save(os.environ['OUTPUT'])",
            }
        )
    assert repaired["command"].endswith(repaired["draft"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expression",
    [
        "r.bars([('1회', 90)], caption='예약', source='표 1')",
        "r.colchart(['1회'], [series(source='표')], note='자료')",
        "r.colchart(['1회'],",
        "r.colchart(**options)",
        "other.colchart([], [], caption='다른 API')",
        "print('r.colchart([], [], source=1)')",
        "r.table(None, ['구분'], rows=[['기관']])",
    ],
)
async def test_draft_checks_allow_other_calls_and_unfinished_blocks(expression):
    with drafts.chat(str(uuid4()), []):
        result = await drafts.composer({"hwpx"}).ainvoke(
            {
                "kind": "hwpx",
                "title": "계획",
                "code": "from gosu import Book\nr = Book()\n" + expression,
            }
        )
    assert result["draft"] and "base" in result["next"]
    assert "command" not in result and "error" not in result
    assert "colchart" not in result["next"]


@pytest.mark.asyncio
async def test_draft_catches_missing_table_rows_before_asking_for_review():
    with drafts.chat(str(uuid4()), []):
        result = await drafts.composer({"hwpx"}).ainvoke(
            {
                "kind": "hwpx",
                "title": "계획",
                "code": "from gosu import Book\nb = Book()\nb.table(['기관'], [['몰디']])",
            }
        )
    assert "command" not in result
    assert "table(None" in result["next"] and "rows" in result["next"]


def test_login_expiry_needs_user_action_before_same_model_retry():
    import httpx
    import openai

    from app.agent_runtime.middleware_registry import build_middleware_instances
    from app.agent_runtime.runtime.models import _is_retryable_model_error

    (configured,) = build_middleware_instances([{"type": "model_retry", "params": {}}])
    for check in (_is_retryable_model_error, configured.retry_on):
        for status, retry in ((401, False), (503, True)):
            err = openai.APIStatusError(
                "private",
                response=httpx.Response(
                    status, request=httpx.Request("POST", "https://provider.invalid")
                ),
                body={},
            )
            assert check(err) is retry
            if not retry:
                wrapped = RuntimeError("wrapped")
                wrapped.__cause__ = err
                assert not check(wrapped)
