"""Check the bundled SheetJS generator's scalar-only worksheets against its private input."""

import json
from decimal import Decimal
from zipfile import BadZipFile

from defusedxml import ElementTree

from app.services.artifacts.office_checks import read_package
from app.services.execution_contract.identity import ContractError


def column(index: int) -> str:
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def scalar(value: object) -> tuple[str, str | Decimal]:
    if isinstance(value, bool):
        return "b", "1" if value else "0"
    if isinstance(value, str):
        return "str", value
    if isinstance(value, (int, float)):
        number = Decimal(str(value))
        if number.is_finite():
            return "n", number
    raise ValueError("Unsupported cell")


def cells(sheet: dict):
    rows = [sheet["headers"], *sheet["rows"]]
    data = {}
    for i, row in enumerate(rows, 1):
        if not isinstance(row, list) or len(row) > 16384:
            raise ValueError("Unsupported row")
        for j, value in enumerate(row, 1):
            if value is not None:
                data[column(j) + str(i)] = scalar(value)
    if not data or len(data) > 10000:
        raise ValueError("Unsupported sheet")
    return data


def verify(data: bytes, raw: bytes) -> None:
    try:
        parts = read_package(data)
        workbook = ElementTree.fromstring(parts["xl/workbook.xml"])
        sheets = workbook.findall(".//{*}sheet")
        originals = json.loads(raw)["sheets"]
        paths = {f"xl/worksheets/sheet{i + 1}.xml" for i in range(len(sheets))}
        if (
            not sheets
            or not isinstance(originals, list)
            or paths != {k for k in parts if k.startswith("xl/worksheets/")}
        ):
            raise ValueError("Unexpected workbook")
        for i, (sheet, original) in enumerate(zip(sheets, originals, strict=True), 1):
            if sheet.get("name") != original["name"]:
                raise ValueError("Sheet name changed")
            expected = cells(original)
            root = ElementTree.fromstring(parts[f"xl/worksheets/sheet{i}.xml"])
            if root.find(".//{*}f") is not None:
                raise ValueError("Unexpected formula")
            for cell in root.findall(".//{*}c"):
                kind, want = expected.pop(cell.attrib["r"])
                [node] = cell.findall("{*}v")
                text = node.text or ""
                if cell.get("t", "n") != kind or (Decimal(text) if kind == "n" else text) != want:
                    raise ValueError("Unexpected cell")
            if expected:
                raise ValueError("Missing cells")
    except (
        KeyError,
        TypeError,
        ValueError,
        ArithmeticError,
        BadZipFile,
        ElementTree.ParseError,
        RuntimeError,
        OSError,
    ) as exc:
        raise ContractError("invalid_output") from exc
