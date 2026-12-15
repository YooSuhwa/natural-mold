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
_THRESHOLD = r"(?P<op><>|>=|<=|=|>|<)(?P<value>-?\d{1,12}(?:\.\d{1,10})?)(?P<pct>%?)"
_LABEL = r'"([^"\x00-\x1f]{1,80})"'
_BRANCH = re.compile(rf"IF\((?:ABS\(({REF})(?:-({REF}))?\)|({REF})){_THRESHOLD},{_LABEL},")
COUNT = re.compile(rf'COUNTIF\(({REF}:{REF}),"({_THRESHOLD}|\*|[\w .-]{{1,60}}\*?)"\)')


def _compare(value: Decimal, condition: re.Match) -> bool:
    target = Decimal(condition["value"]) / (100 if condition["pct"] else 1)
    return _COMPARE[condition["op"]](value, target)


def classify(
    expr: str,
    values: dict[str, str] | None = None,
    number: Callable[[str], Decimal] = Decimal,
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
        if values is not None and result is None:
            value = number(values[ref])
            if delta:
                value -= number(values[delta])
            if _compare(abs(value) if match[1] else value, match):
                result = match[7]
        depth += 1
        rest = rest[match.end() :]
    tail = re.fullmatch(_LABEL + r"\)" * depth, rest)
    if not refs or not tail:
        raise ValueError("Unsupported formula")
    return refs, result or tail[1]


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
        return Decimal(sum(_compare(number(values[ref]), condition) for ref in refs))
    pattern = condition[2].casefold()
    if pattern.endswith("*"):
        return Decimal(
            sum(
                ref in text_cells and values[ref].casefold().startswith(pattern[:-1])
                for ref in refs
            )
        )
    return Decimal(sum(values[ref].casefold() == pattern for ref in refs))
