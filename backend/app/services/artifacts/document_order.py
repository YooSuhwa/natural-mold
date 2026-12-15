"""Stable ordering of one complete HWPX grid. Cell styles belong to positions."""

import re
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.document_editing import EditorInput, Sha256

NUMBER = re.compile(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?%?")
FOOTERS = {"합계", "계", "총계", "총합", "소계", "평균", "total", "subtotal", "average"}


class Sort(EditorInput):
    page: int = Field(ge=1, le=50)
    table: int = Field(ge=1, le=500)
    column: str = Field(min_length=1, max_length=80)
    order: Literal["ascending", "descending"]


class Request(EditorInput):
    base_version_id: UUID
    base_sha256: Sha256
    request_id: UUID
    sort: Sort


def changes(fields: list[dict], page: int, table: int, column: str, order: str) -> list[dict]:
    cells = [f for f in fields if f["kind"] == "cell" and f["table"] == table]
    if not cells or any(c.get("page") != page for c in cells):
        raise ValueError("Unknown table")
    width = max(c["column"] for c in cells)
    height = max(c["row"] for c in cells)
    if width < 2 or height < 3 or width * height != len(cells) or len(cells) > 240:
        raise ValueError("Unsupported dimensions")
    indexed = {(c["row"], c["column"]): c for c in cells}
    if len(indexed) != len(cells):
        raise ValueError("Duplicate cell")
    matrix = [[indexed[(r, c)] for c in range(1, width + 1)] for r in range(1, height + 1)]
    names = [cell["value"].strip() for cell in matrix[0]]
    if names.count(column) != 1 or order not in ("ascending", "descending"):
        raise ValueError("Ambiguous header")
    position = names.index(column)
    rows = matrix[1:]
    while rows and rows[-1][0]["value"].strip().lower() in FOOTERS:
        rows.pop()
    if len(rows) < 2 or any(r[0]["value"].strip().lower() in FOOTERS for r in rows):
        raise ValueError("Grouped or empty table")
    values = [row[position]["value"].strip() for row in rows]
    if not all(values) or any(len(c["value"]) > 80 for row in rows for c in row):
        raise ValueError("Unsupported contents")
    if all(NUMBER.fullmatch(s) for s in values) and len({s.endswith("%") for s in values}) == 1:
        keys = [Decimal(s.rstrip("%").replace(",", "")) for s in values]
        permutation = sorted(range(len(rows)), key=keys.__getitem__, reverse=order == "descending")
    elif not any(re.match(r"[+\-\d]", v) for v in values):
        permutation = sorted(
            range(len(rows)), key=lambda n: values[n].casefold(), reverse=order == "descending"
        )
    else:
        raise ValueError("Mixed units")
    return [
        {"index": a["index"], "before": a["value"], "after": b["value"]}
        for old, n in zip(rows, permutation, strict=True)
        for a, b in zip(old, rows[n], strict=True)
        if a["value"] != b["value"]
    ]
