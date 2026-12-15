"""Verify a slide series against both its cache and its embedded sheet."""

import io
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Annotated, Protocol
from xml.etree.ElementTree import Element
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree
from pydantic import Field, model_validator

from app.schemas.document_editing import EditorInput
from app.services.artifacts import office_checks

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
Label = Annotated[str, Field(min_length=1, max_length=10, pattern=r"^[가-힣a-zA-Z0-9_-]+$")]
BOX = re.compile(rb'<p:xfrm><a:off x="-?\d+" y="-?\d+"/><a:ext cx="\d+" cy="\d+"/></p:xfrm>')


class SlideChart(EditorInput):
    name: Label
    categories: list[Label] = Field(min_length=2, max_length=6)
    values: list[Annotated[int, Field(strict=True, ge=0, le=999999)]] = Field(
        min_length=2, max_length=6
    )

    @model_validator(mode="after")
    def valid_series(self):
        if (
            len(self.categories) != len(self.values)
            or len(set(self.categories)) != len(self.categories)
            or not any(self.values)
        ):
            raise ValueError("Invalid chart categories or values")
        return self

    def spec(self):
        return {
            "type": "chart",
            "chart": "bar",
            "categories": self.categories,
            "series": [{"name": self.name, "values": self.values}],
            "x": 60,
            "y": 238,
            "w": 950,
            "h": 390,
            "dataLabels": True,
        }


def one(root: Element, name: str) -> Element:
    found = root.findall(".//{*}" + name)
    if len(found) != 1:
        raise ValueError("Missing or ambiguous chart element")
    return found[0]


class ChartData(Protocol):
    name: str
    categories: list[str]

    @property
    def values(self) -> Sequence[int | Decimal]: ...


def relationship(parts: dict[str, bytes], source: str, node: Element, kind: str) -> str:
    folder, name = source.rsplit("/", 1)
    links = ElementTree.fromstring(parts[f"{folder}/_rels/{name}.rels"])
    rid = node.attrib[f"{{{REL}}}id"]
    records = [
        item for item in links if item.get("Id") == rid or item.get("Type") == REL + "/" + kind
    ]
    if len(records) != 1 or not rid:
        raise ValueError("Missing or ambiguous chart relationship")
    target = records[0].attrib["Target"]
    if records[0].attrib != {
        "Id": rid,
        "Type": REL + "/" + kind,
        "Target": target,
    }:
        raise ValueError("Wrong chart relationship")
    return target


def link(parts: dict[str, bytes], source: str, node: Element, kind: str, target: str):
    if relationship(parts, source, node, kind) != target:
        raise ValueError("Wrong chart relationship")


def verify_book(data: bytes, chart: ChartData, *, omit_blank_corner: bool = False):
    with ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist()) > 20 or sum(item.file_size for item in z.infolist()) > 131072:
            raise ValueError("Unexpected embedded workbook size")
    parts = office_checks.read_package(data)
    sheet = one(ElementTree.fromstring(parts["xl/workbook.xml"]), "sheet")
    link(parts, "xl/workbook.xml", sheet, "worksheet", "worksheets/sheet1.xml")
    if sheet.get("name") != "Sheet1":
        raise ValueError("Wrong worksheet")
    strings = [
        one(si, "t").text or "" for si in ElementTree.fromstring(parts["xl/sharedStrings.xml"])
    ]
    cells = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"])
    actual = {}
    for cell in cells.findall(".//{*}c"):
        key = cell.attrib["r"]
        if key in actual or len(cell) != 1:
            raise ValueError("Duplicated or calculated chart cell")
        value = one(cell, "v").text or ""
        if key in {"A1", "B1"} or key.startswith("A"):
            if cell.get("t") != "s" or not value.isdecimal() or int(value) >= len(strings):
                raise ValueError("Invalid chart label")
            value = strings[int(value)]
        elif cell.get("t", "n") != "n":
            raise ValueError("Expected numeric chart cell")
        actual[key] = value
    expected = {"A1": "", "B1": chart.name}
    if omit_blank_corner and "A1" not in actual:
        del expected["A1"]
    for i, (label, n) in enumerate(zip(chart.categories, chart.values, strict=True), 2):
        expected[f"A{i}"] = label
        expected[f"B{i}"] = str(n)
    if actual != expected:
        raise ValueError("Changed embedded chart data")


def verify(
    parts: dict[str, bytes],
    slide: str,
    frame: Element,
    index: int,
    chart: ChartData,
    *,
    require_labels: bool = True,
    printed: bool = False,
    horizontal: bool = False,
) -> None:
    path = f"ppt/charts/chart{index}.xml"
    try:
        link(parts, slide, one(frame, "chart"), "chart", f"../charts/chart{index}.xml")
        root = ElementTree.fromstring(parts[path])
        book = relationship(parts, path, one(root, "externalData"), "package")
        short_name = printed and book == f"../embeddings/Microsoft_Excel_Sheet{index}.xlsx"
        if not short_name and book != f"../embeddings/Microsoft_Excel_Worksheet{index}.xlsx":
            raise ValueError("Wrong chart workbook")
        verify_book(parts["ppt/" + book.removeprefix("../")], chart, omit_blank_corner=short_name)
        bars = one(root, "barChart")
        if one(bars, "barDir").get("val") != ("bar" if horizontal else "col") or (
            require_labels and one(bars, "showVal").get("val") != "1"
        ):
            raise ValueError("Changed chart display")
        series = one(root, "ser")
        last = len(chart.values) + 1
        for field, ref, values in [
            ("tx", "$B$1", [chart.name]),
            ("cat", f"$A$2:$A${last}", chart.categories),
            ("val", f"$B$2:$B${last}", [str(v) for v in chart.values]),
        ]:
            cache = one(series, field)
            points = cache.findall(".//{*}pt")
            if (
                one(cache, "f").text != "Sheet1!" + ref
                or one(cache, "ptCount").get("val") != str(len(values))
                or [(p.get("idx"), one(p, "v").text) for p in points]
                != [(str(i), v) for i, v in enumerate(values)]
            ):
                raise ValueError("Stale slide chart")
    except (KeyError, ElementTree.ParseError, BadZipFile) as error:
        raise ValueError("Invalid chart package") from error
