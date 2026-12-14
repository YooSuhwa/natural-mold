"""Check chart caches, labels and the heights of the bars drawn in a printed page."""

import re
from dataclasses import dataclass
from typing import Annotated
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from pydantic import Field

from app.services.artifacts import slide_charts
from app.services.artifacts.slide_charts import one


def compact(value: str) -> str:
    return "".join(value.split())


@dataclass(frozen=True)
class Bars:
    labels: list[str]
    series: list[str]
    values: list[list[int]]
    visible_numbers: bool
    sheet: bool
    title: str
    legend: bool = True

    def check(self, caption: str, shapes: list[list[float]]):
        heights = [v for row in self.values for v in row]
        if min(heights) <= 0 or len(heights) < 2:
            raise ValueError("Unsupported column series")
        suffix = ""
        for label, row in zip(self.labels, self.values, strict=True):
            if self.visible_numbers and self.sheet:
                suffix += "".join(map(str, row))
            suffix += label
        if self.visible_numbers and not self.sheet:
            suffix += "".join(map(str, heights))
        if self.legend:
            suffix += "".join(self.series)
        suffix = compact(suffix)
        title = compact(self.title)
        body = caption.replace(",", "")
        if not body.startswith(title) or not body.endswith(suffix):
            raise ValueError("Changed printed chart labels")
        axis = body[len(title) : -len(suffix)]
        if not any(
            axis == "".join(str(tick * step) for tick in range(count + 1))
            for step in (n * 10**i for i in range(10) for n in (1, 2, 5, 25))
            for count in range(2, 17)
            if count * step >= max(heights)
        ):
            raise ValueError("Unexpected chart scale")
        groups: dict[tuple[int, int], list[list[float]]] = {}
        for box in shapes:
            lft, bottom, right, _ = box
            groups.setdefault((round(bottom), round(right - lft)), []).append(box)
        matches = 0
        for group in groups.values():
            if len(group) != len(heights):
                continue
            boxes = sorted(group)
            if any(a[2] > b[0] + 0.1 for a, b in zip(boxes, boxes[1:], strict=False)):
                continue
            lengths = [b[3] - b[1] for b in boxes]
            factor = max(lengths) / max(heights)
            if max(lengths) >= 12 and all(
                abs(actual - v * factor) < 0.2 for actual, v in zip(lengths, heights, strict=True)
            ):
                matches += 1
        if matches != 1:
            raise ValueError("Changed printed column heights")


def points(series: Element, field: str):
    return [one(p, "v").text or "" for p in one(series, field).findall(".//{*}pt")]


def columns(raw: bytes, *, sheet: bool) -> Bars:
    root = ElementTree.fromstring(raw)
    bars = one(root, "barChart")
    if one(bars, "barDir").get("val") != "col":
        raise ValueError("Unsupported chart type")
    series = bars.findall("{*}ser")
    if not 1 <= len(series) <= (2 if sheet else 1):
        raise ValueError("Unsupported chart series")
    categories = points(series[0], "cat")
    if not 2 <= len(categories) <= 12 or any(points(s, "cat") != categories for s in series):
        raise ValueError("Changed categories")
    values = [list(map(int, points(s, "val"))) for s in series]
    if any(len(v) != len(categories) for v in values):
        raise ValueError("Missing column")
    show = bars.findall(".//{*}showVal")
    if len(show) > 1 or any(n.get("val") not in ("1", "0") for n in show):
        raise ValueError("Ambiguous labels")
    labels = bool(show and show[0].get("val") == "1")
    if sheet and not labels:
        raise ValueError("Unverified sheet labels")
    return Bars(
        categories,
        [one(one(s, "tx"), "v").text or "" for s in series],
        [list(row) for row in zip(*values, strict=True)],
        labels,
        sheet,
        "".join(n.text or "" for n in root.findall(".//{*}title//{*}t")),
        sheet or root.find(".//{*}legend") is not None,
    )


class PrintedSeries(slide_charts.SlideChart):
    name: Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[^\x00-\x1f]+$")]
    categories: list[
        Annotated[str, Field(min_length=1, max_length=12, pattern=r"^[^\x00-\x1f]+$")]
    ] = Field(min_length=2, max_length=8)
    values: list[Annotated[int, Field(strict=True, ge=0, le=999999)]] = Field(
        min_length=2, max_length=8
    )


def slide(parts: dict[str, bytes], path: str, root: Element, index: int) -> Bars:
    frame = one(root, "graphicFrame")
    chart = columns(parts[f"ppt/charts/chart{index}.xml"], sheet=False)
    model = PrintedSeries(
        name=chart.series[0], categories=chart.labels, values=[v[0] for v in chart.values]
    )
    slide_charts.verify(parts, path, frame, index, model, require_labels=chart.visible_numbers)
    return chart


def sheet(parts: dict[str, bytes], cells: dict[str, str]) -> Bars | None:
    charts = [name for name in parts if re.fullmatch(r"xl/charts/chart\d+\.xml", name)]
    if not charts:
        return None
    if charts != ["xl/charts/chart1.xml"]:
        raise ValueError("Unexpected chart")
    raw = parts[charts[0]]
    chart = columns(raw, sheet=True)
    for i, label in enumerate(chart.labels, 2):
        if cells[f"A{i}"] != label:
            raise ValueError("Unexpected chart range")
        for j, name in enumerate(chart.series, 66):
            col = chr(j)
            if cells[f"{col}1"] != name or cells[f"{col}{i}"] != str(chart.values[i - 2][j - 66]):
                raise ValueError("Changed chart source")
    return chart
