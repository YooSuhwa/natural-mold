import io
from graphlib import CycleError
from zipfile import ZipFile

import pytest
from defusedxml import ElementTree

from app.services.artifacts import office_checks, office_fields
from app.services.document_studio import authored, calculated

XML = "xl/worksheets/sheet1.xml"


def reservation_sheet(extra="", *, actual=74, delta=0):
    labels = (
        'IF(ABS(E6)&lt;=2,"A 최적",IF(ABS(E6)&lt;=5,"B 양호",'
        'IF(ABS(E6)&lt;=8,"C 보통","D 비권장")))'
    )
    cells = f"""
    <c r="B2"><v>120</v></c>
    <c r="C2"><v>{actual}</v></c>
    <c r="D2"><f>B2-C2</f><v/></c>
    <c r="E2"><f>IFERROR(C2/B2,0)</f><v/></c>
    <c r="F2"><f>IF($E2&gt;=85%,"높음","보통")</f><v/></c>
    <c r="G2"><f>G3+G4</f><v/></c>
    <c r="G3"><v>14</v></c><c r="G4"><v>5</v></c>
    <c r="C6" s="1"><v>{46395 + delta}</v></c>
    <c r="D6" s="1"><v>46395</v></c>
    <c r="E6"><f>C6-J6</f><v/></c>
    <c r="J6" s="1"><v>46395</v></c>
    <c r="F6"><f>{labels}</f><v/></c>
    <c r="F7" t="inlineStr"><is><t>A 최적</t></is></c>
    <c r="F8"><f>COUNTIF($F$6:$F$7,"a*")</f><v/></c>
    <c r="G8"><f>COUNTIF(E2:E2,"&gt;=0.7")</f><v/></c>
    {extra}"""
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("[Content_Types].xml", "<Types></Types>")
        z.writestr("_rels/.rels", "<Relationships></Relationships>")
        z.writestr("xl/workbook.xml", '<workbook><sheet name="예약"/></workbook>')
        z.writestr(
            "xl/styles.xml",
            "<styleSheet><numFmts>"
            '<numFmt numFmtId="164" formatCode="[$-412]yyyy-mm-dd (aaa)"/></numFmts>'
            '<cellXfs><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>',
        )
        z.writestr(XML, f"<sheetData>{cells}</sheetData>")
    return stream.getvalue()


@pytest.mark.parametrize(
    ("delta", "grade", "count"),
    [(0, "A 최적", "2"), (-3, "B 양호", "1"), (7, "C 보통", "1"), (-9, "D 비권장", "1")],
)
def test_calculate_and_reopen_sheet_with_dates_and_classification(delta, grade, count):
    data, stats = authored.inspect(reservation_sheet(delta=delta), "xlsx")
    assert stats["uncached"] == 0
    parts = office_checks.check_office(data, "xlsx")
    _, values, expressions = office_checks.sheet_values(parts)
    assert (values["D2"], values["G2"], values["F2"]) == ("46", "19", "보통")
    assert (values["E6"], values["F6"], values["F8"], values["G8"]) == (
        str(delta),
        grade,
        count,
        "0",
    )
    assert len(expressions) == 8
    grade_cell = ElementTree.fromstring(parts[XML]).find(".//{*}c[@r='F6']")
    assert grade_cell is not None and grade_cell.get("t") == "str"
    assert calculated.populate(data, parts) == data
    assert office_fields.sheet_context(data)["labels"]["D6"] == "2027-01-08"
    assert office_fields.sheet_context(data)["calculated"]["F6"]["value"] == grade


def test_validate_only_the_declared_edit_and_reject_incorrect_text_cache():
    a, _ = authored.inspect(reservation_sheet(), "xlsx")
    b, _ = authored.inspect(reservation_sheet(actual=108), "xlsx")
    change = [{"address": "C2", "before": "74", "after": "108"}]
    result = office_fields.verify_sheet(a, b, change)
    parts = office_checks.check_office(result, "xlsx")
    values = office_checks.sheet_values(parts)[1]
    assert (values["D2"], values["F2"], values["G8"]) == ("12", "높음", "1")
    stale = parts[XML]
    with pytest.raises(ValueError, match="Stale formula"):
        office_checks.sheet_values({**parts, XML: stale.replace(b"<v>1</v>", b"<v>0</v>")})
    with pytest.raises(ValueError, match="Stale formula"):
        office_checks.sheet_values(
            {**parts, XML: parts[XML].replace("<v>높음</v>".encode(), "<v>보통</v>".encode())}
        )


def test_invalid_formula_diagnostics_identify_all_problem_cells_without_echoing_text():
    extra = (
        '<c r="A9"><f>INDIRECT("private")</f></c><c r="A10"><f>WEBSERVICE("private")</f><v/></c>'
    )
    package = office_checks.read_package(reservation_sheet(extra))
    diagnostic = calculated.formula_issues(package)
    assert diagnostic == ["A9", "A10"]


@pytest.mark.parametrize(
    "expr",
    [
        'IF(A1=2,"1",WEBSERVICE("x"))',
        'IF(ABS(A1=0,"A","B")',
        'IF(A1)=2,"x","y")',
        'COUNTIF(A1:B3,"a*")',
        'COUNTIF(A1:A2,"*a*b*")',
        "A1+[book.xlsx]B1",
        "IF(A1=0,0,C1/B1)",
        "IF(B1=0,0,C1/B1)+C2",
    ],
)
def test_rejects_unchecked_formula_parts(expr):
    with pytest.raises(ValueError, match="Unsupported"):
        office_checks.operands(expr)


def test_recompute_only_unchanged_date_and_grade_caches_in_a_partial_engine_result():
    from app.services.artifacts import document_properties

    original, _ = authored.inspect(reservation_sheet(), "xlsx")
    edited, _ = authored.inspect(reservation_sheet(delta=4), "xlsx")
    change = [{"address": "C6", "before": "46395", "after": "46399"}]
    xml = office_checks.read_package(edited)[XML]
    retained = xml.replace(b"<v>4</v>", b"<v>0</v>").replace(
        "<v>B 양호</v>".encode(), "<v>A 최적</v>".encode()
    )
    proposed = document_properties.replace_parts(edited, {XML: retained})
    verified = office_fields.verify_sheet(original, proposed, change)
    values = office_checks.sheet_values(office_checks.check_office(verified, "xlsx"))[1]
    assert (values["E6"], values["F6"], values["F8"]) == ("4", "B 양호", "1")
    wrong = retained.replace("<v>A 최적</v>".encode(), "<v>C 보통</v>".encode())
    with pytest.raises(ValueError, match="Stale formula"):
        office_fields.verify_sheet(
            original, document_properties.replace_parts(edited, {XML: wrong}), change
        )


@pytest.mark.parametrize(
    ("epoch", "serial", "expected"),
    [
        ("false", "59", "1900-02-28"),
        ("0", "60", None),
        ("0", "61", "1900-03-01"),
        ("1", "0", "1904-01-01"),
        ("true", "1", "1904-01-02"),
        ("0", "9999999", None),
    ],
)
def test_date_labels_respect_epoch_and_skip_non_calendar_days(epoch, serial, expected):
    from app.services.artifacts.sheet_dates import date_labels

    parts = office_checks.read_package(reservation_sheet())
    parts["xl/workbook.xml"] = f'<workbook><workbookPr date1904="{epoch}"/></workbook>'.encode()
    assert date_labels(parts, {"D6": serial, "B2": "46395"}).get("D6") == expected


@pytest.mark.parametrize("delta", [-5, 0, 3])
def test_date_counts_and_absolute_intervals_survive_reopening(delta):
    cells = """
    <c r="A12"><v>46395</v></c>
    <c r="A13" t="inlineStr"><is><t>46395</t></is></c>
    <c r="A14" t="inlineStr"><is><t>영월</t></is></c>
    <c r="A15" t="n"/>
    <c r="A16"><f>IF(E6&gt;0,"후","전")</f></c>
    <c r="B12"><f>COUNT(A12:$A$17)</f></c>
    <c r="B13"><f>COUNTIF(A12:A17,"*")</f></c>
    <c r="B14"><f>ABS($C6-J$6)</f></c>
    <c r="B15"><f>ABS(E6)</f></c>
    <c r="B16"><f>COUNTA(A12:A17)</f></c>
    <c r="B17"><f>IF(ABS(C6-$J$6)&lt;=3,"가까움","멀리")</f></c>
    <c r="B18"><f>COUNTIF(A12:A17,"4*")</f></c>
    """
    raw = reservation_sheet(cells, delta=delta)
    assert calculated.formula_issues(office_checks.read_package(raw)) == []
    data, stats = authored.inspect(raw, "xlsx")
    assert stats["uncached"] == 0
    parts = office_checks.check_office(data, "xlsx")
    _, values, _ = office_checks.sheet_values(parts)
    assert [values[f"B{i}"] for i in range(12, 19)] == [
        "1",
        "3",
        str(abs(delta)),
        str(abs(delta)),
        "4",
        "가까움" if abs(delta) <= 3 else "멀리",
        "1",
    ]
    assert calculated.populate(data, parts) == data


@pytest.mark.parametrize(
    "expr",
    [
        "COUNT(A1:B3)",
        "COUNT(A1:A20000)",
        "ABS(A1-INDIRECT(A2))",
        "ABS(A1-B2)+A3",
        'IF(ABS(A1-X!B2)=0,"A","B")',
    ],
)
def test_counts_and_date_intervals_reject_unbounded_or_undeclared_operands(expr):
    with pytest.raises(ValueError, match="Unsupported"):
        office_checks.operands(expr)


def test_classify_by_live_threshold_cells_and_recheck_dependent_counts():
    from app.services.artifacts import document_properties

    markup = """
    <c r="K14"><f>ABS(C6-J6)</f></c>
    <c r="L14"><f>IF(K14&lt;=$J$24,"A",IF(K14&lt;=J$25,"B","C"))</f></c>
    <c r="J24"><v>2</v></c><c r="J25"><f>J24+J26</f></c><c r="J26"><v>3</v></c>
    <c r="L22"><f>COUNTIF(L14:L14,"A")</f></c>
    """
    original, stats = authored.inspect(reservation_sheet(markup, delta=-3), "xlsx")
    assert stats["uncached"] == 0
    parts = office_checks.read_package(original)
    _, vals, exprs = office_checks.sheet_values(parts)
    assert (vals["K14"], vals["L14"], vals["L22"]) == ("3", "B", "0")
    xml = parts[XML].replace(b'<c r="J24"><v>2', b'<c r="J24"><v>3')
    with pytest.raises(ValueError, match="Stale formula"):
        office_checks.sheet_values({**parts, XML: xml})
    proposed = document_properties.replace_parts(original, {XML: xml})
    changes = [{"address": "J24", "before": "2", "after": "3"}]
    saved = office_fields.verify_sheet(original, proposed, changes)
    _, updated, expressions = office_checks.sheet_values(office_checks.check_office(saved, "xlsx"))
    assert (updated["J25"], updated["L14"], updated["L22"]) == ("6", "A", "1")
    assert expressions == exprs


def test_validate_even_unused_thresholds_and_reject_cycles_and_text_numbers():
    expr = 'IF(ABS(A1)<=2,"A",IF(A1<=$B$2,"B","C"))'
    assert office_checks.operands(expr) == ("label", ["A1", "A1", "B2"])
    with pytest.raises(CycleError):
        office_checks.calculation_order({"A1": "B1+B1", "B1": expr})
    with pytest.raises(KeyError, match="B2"):
        office_checks.evaluate(expr, {"A1": "1"})
    with pytest.raises(ValueError, match="Expected numeric condition"):
        office_checks.evaluate(expr, {"A1": "1", "B2": "5"}, {"B2"})


@pytest.mark.parametrize("rhs", ["B2%", "X!B2", "B2+C2", "[book.xlsx]B2", "INDIRECT(A1)"])
def test_only_single_cell_thresholds_within_the_sheet(rhs):
    with pytest.raises(ValueError, match="Unsupported formula"):
        office_checks.operands(f'IF(A1<={rhs},"yes","no")')


def _sheet_with_threshold(expr, *, anchor="I12", span="I12:J12", rule="expression"):
    from app.services.artifacts import document_properties

    data = reservation_sheet(f'<c r="{anchor}"><v>0.85</v></c>')
    cells = office_checks.read_package(data)[XML]
    sheet = (
        b"<worksheet>"
        + cells
        + (
            f'<mergeCells><mergeCell ref="{span}"/></mergeCells>'
            '<conditionalFormatting sqref="E2:E6">'
            f'<cfRule type="{rule}" operator="greaterThanOrEqual" priority="1" dxfId="0">'
            f"<formula>{expr}</formula></cfRule></conditionalFormatting></worksheet>"
        ).encode()
    )
    return document_properties.replace_parts(data, {XML: sheet})


@pytest.mark.parametrize(
    ("expression", "kind"),
    [
        ("$E2&gt;=$J$12", "expression"),
        ("AND($E2&gt;=0.7,$E2&lt;$J$12)", "expression"),
        ("= $E2 &gt; $j$12", "expression"),
        ("$J$12", "cellIs"),
    ],
)
def test_review_reports_wrong_conditional_threshold_inside_a_merge(expression, kind):
    with pytest.raises(authored.SourceError, match="조건부 서식.*J12.*I12"):
        authored.inspect(_sheet_with_threshold(expression, rule=kind), "xlsx")


def test_merged_threshold_handles_multiple_rows_and_base_26_columns():
    with pytest.raises(authored.SourceError, match="조건부 서식.*AA13.*Z12"):
        authored.inspect(
            _sheet_with_threshold("$E2&lt;=$AA$13", anchor="Z12", span="Z12:AB13"), "xlsx"
        )


@pytest.mark.parametrize(
    "expr",
    [
        "$E2&gt;=$I$12",
        "AND($E2&gt;=$I$12,$E2&lt;$K$12)",
        '$E2="$J$12"',
        "ISBLANK($J$12)",
        "$E2&gt;=Sheet2!$J$12",
        "$E2&gt;=J12",
        "$E2&gt;=$J$121",
    ],
)
def test_does_not_rewrite_other_conditional_rules_or_treat_them_as_thresholds(expr):
    data, _ = authored.inspect(_sheet_with_threshold(expr), "xlsx")
    root = ElementTree.fromstring(office_checks.read_package(data)[XML])
    expected = ElementTree.fromstring(f"<formula>{expr}</formula>").text
    assert root.findtext(".//{*}formula") == expected
