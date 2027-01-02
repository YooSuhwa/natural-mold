"""Catch fixed thresholds that refer to an empty member of a merged range."""

import re
from xml.etree.ElementTree import Element

from app.services.artifacts.sheet_conditions import REF
from app.services.document_studio.sources import SourceError

_ABSOLUTE = r"\$[A-Z]{1,3}\$[1-9][0-9]{0,6}"
_COMPARISON = re.compile(rf"{REF}\s*(?:[<>]=?)\s*({_ABSOLUTE})")
_COORD = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")


def _coord(addr: str) -> tuple[int, int] | None:
    if not (match := _COORD.fullmatch(addr)):
        return None
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    return int(match[2]), column


def _targets(rule: Element):
    for item in rule.iterfind("{*}formula"):
        if not item.text or len(item.text) > 256:
            continue
        expr = item.text.strip().upper().removeprefix("=").strip()
        if (
            rule.get("type") == "cellIs"
            and rule.get("operator")
            in {
                "greaterThan",
                "greaterThanOrEqual",
                "lessThan",
                "lessThanOrEqual",
                "between",
                "notBetween",
            }
            and re.fullmatch(_ABSOLUTE, expr)
        ):
            yield expr.replace("$", "")
        if rule.get("type") != "expression" or '"' in expr or "!" in expr:
            continue
        group = re.fullmatch(r"(?:AND|OR)\(([^()]+)\)", expr)
        for test in group[1].split(",") if group else [expr]:
            if match := _COMPARISON.fullmatch(test.strip()):
                yield match[1].replace("$", "")


def check(sheet: Element) -> None:
    if sheet.find("{*}mergeCells") is None:
        return
    targets = {}
    for rule in sheet.iterfind("{*}conditionalFormatting/{*}cfRule"):
        for ref in _targets(rule):
            if coord := _coord(ref):
                targets[ref] = coord
            if len(targets) > 1024:
                raise SourceError("조건부 서식 규칙이 참조하는 기준 셀을 줄여 주세요.")
    if not targets:
        return
    budget = 1_000_000
    for merge in sheet.iterfind("{*}mergeCells/{*}mergeCell"):
        anchor, _, end = merge.get("ref", "").replace("$", "").upper().partition(":")
        start, stop = _coord(anchor), _coord(end)
        if not start or not stop:
            continue
        budget -= len(targets)
        if budget < 0:
            raise SourceError("셀 병합 범위나 조건부 서식 규칙이 참조하는 셀을 줄여 주세요.")
        for ref, (row, col) in targets.items():
            if start[0] <= row <= stop[0] and start[1] <= col <= stop[1] and ref != anchor:
                raise SourceError(
                    f"조건부 서식 규칙이 참조한 {ref} 셀은 병합 범위 안의 빈 칸입니다. "
                    f"왼쪽 위의 {anchor} 셀을 절대 참조하도록 "
                    "해당 규칙만 고쳐 다시 검사하세요."
                )
