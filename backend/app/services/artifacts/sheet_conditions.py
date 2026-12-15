"""Closed subset of single-sheet thresholds and counts, shared by authoring and edits."""

import operator
import re
from collections.abc import Callable, Set
from decimal import Decimal

REF = r"\$?[A-Z]{1,3}\$?[1-9][0-9]{0,5}"
_COMPARE = {
    "=": operator.eq,
    "<>": operator.ne,
    "<": operator.lt,
    ">": operator.gt,
    "<=": operator.le,
    ">=": operator.ge,
}
_OP = r"(?P<op><>|>=|<=|=|>|<)"
_LITERAL = r"(?P<value>-?\d{1,12}(?:\.\d{1,10})?)(?P<pct>%?)"
_LIMIT = rf"{_OP}(?:{_LITERAL}|(?P<limit>{REF}))"
_LABEL = r'"(?P<label>[^"\x00-\x1f]{1,80})"'
_BRANCH = re.compile(rf"IF\((?:ABS\(({REF})(?:-({REF}))?\)|({REF})){_LIMIT},{_LABEL},")
COUNT = re.compile(rf'COUNTIF\(({REF}:{REF}),"({_OP}{_LITERAL}|\*|[\w .-]{{1,60}}\*?)"\)')


def _literal(condition: re.Match) -> Decimal:
    return Decimal(condition["value"]) / (100 if condition["pct"] else 1)


def classify(
    expr: str,
    values: dict[str, str] | None = None,
    number: Callable[[str], Decimal] = Decimal,
    text_cells: Set[str] = frozenset(),
) -> tuple[list[str], str]:
    """Parse every branch, including unreachable branches. Only literal labels are returned."""
    refs: list[str] = []
    result = None
    depth = 0
    rest = expr
    while match := _BRANCH.match(rest):
        ref = (match[1] or match[3]).replace("$", "")
        delta = match[2].replace("$", "") if match[2] else None
        refs.append(ref)
        if delta:
            refs.append(delta)
        limit = match["limit"].replace("$", "") if match["limit"] else None
        if limit:
            refs.append(limit)
        if values is not None:
            if any(key in text_cells for key in (ref, delta, limit) if key):
                raise ValueError("Expected numeric condition")
            target = number(values[limit]) if limit else _literal(match)
            value = number(values[ref])
            if delta:
                value -= number(values[delta])
            if result is None and _COMPARE[match["op"]](abs(value) if match[1] else value, target):
                result = match["label"]
        depth += 1
        rest = rest[match.end() :]
    tail = re.fullmatch(_LABEL + r"\)" * depth, rest)
    if not refs or not tail:
        raise ValueError("Unsupported formula")
    return refs, result or tail["label"]


def count(
    expr: str,
    refs: list[str],
    values: dict[str, str],
    number: Callable[[str], Decimal],
    text_cells: Set[str],
) -> Decimal:
    if expr.startswith("COUNTA("):
        return Decimal(sum(bool(values.get(ref)) or ref in text_cells for ref in refs))
    if expr.startswith("COUNT("):
        return Decimal(sum(ref not in text_cells and bool(values.get(ref)) for ref in refs))
    condition = COUNT.fullmatch(expr)
    if not condition:
        raise ValueError("Unsupported formula")
    if condition["op"]:
        compare, target = _COMPARE[condition["op"]], _literal(condition)
        return Decimal(sum(compare(number(values[ref]), target) for ref in refs))
    pattern = condition[2].casefold()
    if pattern.endswith("*"):
        return Decimal(
            sum(
                ref in text_cells and values[ref].casefold().startswith(pattern[:-1])
                for ref in refs
            )
        )
    return Decimal(sum(values[ref].casefold() == pattern for ref in refs))
