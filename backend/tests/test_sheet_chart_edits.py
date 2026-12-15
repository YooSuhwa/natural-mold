import io
from zipfile import ZipFile

import pytest
from defusedxml import ElementTree

from app.services.artifacts import office_checks, office_fields


def package(first=120, price=1000, total=241000, *, title="지역", cache=120, category="서울"):
    rows = [
        ("서울", first, 1000),
        ("대전", 85, price),
        ("부산", 36, 1000),
    ]
    cells = []
    for i, (place, count, cost) in enumerate(rows, 2):
        cells.append(
            f'<c r="A{i}" t="inlineStr"><is><t>{place}</t></is></c>'
            f'<c r="B{i}"><v>{count}</v></c><c r="C{i}"><v>{cost}</v></c>'
            f'<c r="D{i}"><f>B{i}*C{i}</f><v>{count * cost}</v></c>'
        )
    cells.append(
        f'<c r="B5"><f>SUM(B2:B4)</f><v>{first + 121}</v></c>'
        f'<c r="D5"><f>SUM(D2:D4)</f><v>{total}</v></c>'
    )

    def ref(column, kind, values):
        points = "".join(f'<pt idx="{i}"><v>{v}</v></pt>' for i, v in enumerate(values))
        return (
            f"<{kind}Ref><f>지역!${column}$2:${column}$4</f>"
            f'<{kind}Cache><ptCount val="3"/>{points}</{kind}Cache></{kind}Ref>'
        )

    cat = ref("A", "str", [category, "대전", "부산"])
    series = "".join(
        f"<ser><cat>{cat}</cat><val>{series}</val></ser>"
        for series in [ref("B", "num", [cache, 85, 36]), ref("C", "num", [1000] * 3)]
    )
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<workbook><sheet name="지역"/></workbook>')
        z.writestr("xl/worksheets/sheet1.xml", f"<cells>{''.join(cells)}</cells>")
        z.writestr("xl/charts/chart1.xml", f"<chart><title>{title}</title>{series}</chart>")
    return out.getvalue()


EDITS = [
    {"address": "B2", "before": "120", "after": "130"},
    {"address": "C3", "before": "1000", "after": "900"},
]


def test_refresh_only_unchanged_chart_parts_and_recheck_all_series():
    source = package()
    proposal = package(130, 900, 242500)
    with pytest.raises(ValueError, match="Stale chart"):
        office_checks.check_office(proposal, "xlsx")
    result = office_fields.verify_sheet(source, proposal, EDITS)
    parts = office_checks.check_office(result, "xlsx")
    _, values, formulas = office_checks.sheet_values(parts)
    assert values["B5"] == "251"
    assert values["D5"] == "242500" and len(formulas) == 5
    chart = ElementTree.fromstring(parts["xl/charts/chart1.xml"])
    assert [v.text for v in chart.findall(".//{*}numCache/{*}pt/{*}v")] == [
        "130",
        "85",
        "36",
        "1000",
        "900",
        "1000",
    ]
    assert (
        office_checks.check_office(source, "xlsx")["xl/charts/chart1.xml"]
        != parts["xl/charts/chart1.xml"]
    )


@pytest.mark.parametrize(
    "proposed",
    [
        package(130, 900, 242500, title="다른 지역"),
        package(130, 900, 242500, cache=999),
        package(130, 900, 251000),
        package(130, 900, 242500, category="부산"),
    ],
    ids=["title", "cache", "formula", "category"],
)
def test_refuses_unrelated_chart_changes_and_invalid_formula(proposed):
    with pytest.raises(ValueError, match="Stale|changed"):
        office_fields.verify_sheet(package(), proposed, EDITS)


def test_rejects_wrong_category_even_before_edit():
    with pytest.raises(ValueError, match="Stale"):
        office_checks.check_office(package(category="제주"), "xlsx")


def test_check_ratio_caches_for_booking_and_total_rows():
    def check(cached, seats="120"):
        return office_checks.sheet_values(
            {
                "xl/workbook.xml": b'<workbook><sheet name="Seat"/></workbook>',
                "xl/worksheets/sheet1.xml": (
                    f'<worksheet><c r="C6"><v>{seats}</v></c><c r="D6"><v>74</v></c>'
                    f'<c r="G6"><f>D6/C6</f><v>{cached}</v></c>'
                    '<c r="C7"><f>SUM(C6:C6)</f><v>120</v></c>'
                    '<c r="D7"><f>SUM(D6:D6)</f><v>74</v></c>'
                    '<c r="G7"><f>D7/C7</f><v>0.616666666666667</v></c></worksheet>'
                ).encode(),
            }
        )

    _, values, formulas = check("0.6166666666666667")
    assert values["D6"] == "74" and formulas["G7"] == "D7/C7"
    with pytest.raises(ValueError, match="Stale formula"):
        check("0.61667")
    with pytest.raises(ValueError, match="zero"):
        check("0", "0")


def test_repair_only_stale_ratio_cache_after_numeric_cell_edit():
    def workbook(booked, ratio, attr):
        out = io.BytesIO()
        with ZipFile(out, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("xl/workbook.xml", '<workbook><sheet name="Seats"/></workbook>')
            z.writestr(
                "xl/worksheets/sheet1.xml",
                f'<worksheet><c r="C6"><v>120</v></c>'
                f'<c r="D6"{attr}><v>{booked}</v></c>'
                f'<c r="G6"><f>D6/C6</f><v>{ratio}</v></c></worksheet>',
            )
        return out.getvalue()

    change = [{"address": "D6", "before": "74", "after": "108"}]
    cache = "0.6166666666666667"
    source = workbook(74, cache, ' t="n"')
    result = office_fields.verify_sheet(source, workbook(108, cache, ""), change)
    _, cells, _ = office_checks.sheet_values(office_checks.check_office(result, "xlsx"))
    assert cells["G6"] == "0.9"
    with pytest.raises(ValueError, match="Stale formula"):
        office_fields.verify_sheet(source, workbook(108, "0.8", ""), change)


def test_read_only_sheet_context_includes_labels_and_verified_caches_without_edit_indexes():
    data = package()
    context = office_fields.sheet_context(data)
    assert context["labels"]["A2"] == "서울"
    assert context["calculated"]["D5"] == {"formula": "SUM(D2:D4)", "value": "241000"}
    assert all(
        f["address"] not in context["calculated"] for f in office_fields.fields(data, "xlsx")
    )
    with pytest.raises(ValueError, match="Stale formula"):
        office_fields.sheet_context(package(total=10))


def test_guarded_ratio_checks_the_actual_denominator():
    assert office_checks.evaluate("IF($E$9=0,0,E6/E9)", {"E6": "1", "E9": "0"}) == 0
    with pytest.raises(ValueError, match="Unsupported formula"):
        office_checks.evaluate("IF(E8=0,0,E6/E9)", {"E8": "0", "E6": "1", "E9": "2"})


@pytest.mark.parametrize("formula", ["IFERROR(B1/$B$3,0)", "IF($B$3=0,0,B1/$B$3)"])
def test_repair_dependent_absolute_share_only_when_unchanged_cache(formula):
    path = "xl/worksheets/sheet1.xml"

    def workbook(booked, ratio):
        out = io.BytesIO()
        with ZipFile(out, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("xl/workbook.xml", '<workbook><sheet name="Seats"/></workbook>')
            z.writestr(
                path,
                f'<worksheet><c r="B1"><v>{booked}</v></c>'
                f'<c r="C1"><f>{formula}</f><v>{ratio}</v></c>'
                '<c r="B2"><v>75</v></c>'
                f'<c r="B3"><f>SUM(B1:B2)</f><v>{booked + 75}</v></c></worksheet>',
            )
        return out.getvalue()

    change = [{"address": "B1", "before": "75", "after": "25"}]
    data = office_fields.verify_sheet(workbook(75, "0.5"), workbook(25, "0.5"), change)
    assert office_checks.sheet_values(office_checks.read_package(data))[1]["C1"] == "0.25"
    with pytest.raises(ValueError, match="Stale formula"):
        office_fields.verify_sheet(workbook(75, "0.5"), workbook(25, "0.6"), change)


def test_sum_of_rounded_shares_accepts_one_but_not_wrong_totals_or_money():
    def parts(share_total="1", sales_total="27056000"):
        return {
            "xl/workbook.xml": b'<workbook><sheet name="Sales"/></workbook>',
            "xl/worksheets/sheet1.xml": (
                '<worksheet><c r="E6"><v>9612000</v></c><c r="E7"><v>8544000</v></c>'
                '<c r="E8"><v>8900000</v></c>'
                f'<c r="E9"><f>SUM(E6:E8)</f><v>{sales_total}</v></c>'
                '<c r="F6"><f>IFERROR(E6/$E$9,0)</f><v>0.35526315789473684</v></c>'
                '<c r="F7"><f>IFERROR(E7/$E$9,0)</f><v>0.3157894736842105</v></c>'
                '<c r="F8"><f>IFERROR(E8/$E$9,0)</f><v>0.32894736842105265</v></c>'
                f'<c r="F9"><f>SUM(F6:F8)</f><v>{share_total}</v></c></worksheet>'
            ).encode(),
        }

    assert office_checks.sheet_values(parts())[1]["F9"] == "1"
    with pytest.raises(ValueError, match="Stale formula"):
        office_checks.sheet_values(parts(share_total="0.999999"))
    with pytest.raises(ValueError, match="Stale formula"):
        office_checks.sheet_values(parts(sales_total="27056000.00000001"))
