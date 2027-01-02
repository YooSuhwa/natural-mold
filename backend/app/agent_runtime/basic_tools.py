"""Pure, bounded calculations and request-relative calendar tools."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import (
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Decimal,
    DecimalException,
    DivisionByZero,
    localcontext,
)
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool
from app.agent_runtime.temporal import build_temporal_context, resolve_relative_date_expression
from app.execution_digest import digest


@dataclass(frozen=True)
class Basis:
    """``scheduled``: the run of a schedule, also when its owner starts it by hand."""

    request: UUID
    accepted: datetime
    zone: str
    calculator: bool = True
    scheduled: bool = False


_current = ContextVar[Basis | None]("calendar_basis", default=None)


@contextmanager
def basic_tools_scope(metadata: Mapping[str, Any] | None) -> Iterator[None]:
    raw = (metadata or {}).get("basic_tools_v2")
    basis = (
        Basis(
            UUID(raw[0]),
            datetime.fromisoformat(raw[1]),
            ZoneInfo(raw[2]).key,
            len(raw) == 3 or raw[3] is True,
            len(raw) > 4,
        )
        if raw
        else None
    )
    token = _current.set(basis)
    try:
        yield
    finally:
        _current.reset(token)


def basis_now() -> Basis | None:
    return _current.get()


def calendar_prompt(zone: str, calculator: bool = True, *, scheduled: bool = False) -> str:
    reference = "회차 예정" if scheduled else "요청 접수"
    return (
        f"적용 시간대는 {zone}입니다. 현재 날짜와 시각은 current_datetime으로 확인하세요. "
        "상대 날짜와 기간은 current_datetime을 먼저 호출하지 말고 "
        "resolve_relative_date로 확인하세요. "
        f"{reference} 시각이 기준입니다. 월요일부터 일요일까지 한 주 전체는 ‘지난주’처럼 "
        "기간 하나로 한 번만 조회하세요. "
        "날짜가 필요 없는 작업에서는 current_datetime과 resolve_relative_date를 호출하지 마세요. "
        + ("계산 전에는 단위와 통화를 확인하세요." if calculator else "")
    )


def calendar_range(basis: Basis, expression: str) -> dict:
    zone = ZoneInfo(basis.zone)
    now = basis.accepted.astimezone(zone)
    day = now.date()
    compact = "".join(expression.split())
    error = {"success": False, "error": "clarification_required"}
    if not re.fullmatch(
        r"어제|오늘|내일|모레|최근7일|(?:(?:이번|다음|지난)주)?[월화수목금토일]요일|(?:이번|다음|지난)(?:주말?|달)|주말",
        compact,
    ):
        return error
    rolling_edges = None
    if compact == "최근7일":
        upper = basis.accepted.astimezone(UTC)
        lower = upper - timedelta(days=7)
        rolling_edges = [lower.isoformat(), upper.isoformat()]
        start = lower.astimezone(zone).date()
        end = (upper - timedelta(microseconds=1)).astimezone(zone).date()
    elif compact.endswith("달"):
        i = day.year * 12 + day.month - 1 + {"이번달": 0, "다음달": 1, "지난달": -1}[compact]
        start = date(i // 12, i % 12 + 1, 1)
        end = date((i + 1) // 12, (i + 1) % 12 + 1, 1) - timedelta(days=1)
    elif compact == "지난주":
        start = day - timedelta(days=7 + day.weekday())
        end = start + timedelta(days=6)
    else:
        result = resolve_relative_date_expression(compact, now=now, timezone=basis.zone)
        if not result["success"]:
            return error
        start, end = (
            date.fromisoformat(result["start_date"]),
            date.fromisoformat(result["end_date"]),
        )
    from app.agent_runtime.temporal import _date_payload

    result = _date_payload(label=expression, start=start, end=end, now=now, timezone=basis.zone)
    edges = rolling_edges or []
    if not edges:
        for d in (start, end + timedelta(days=1)):
            local = datetime.combine(d, time.min, tzinfo=zone)
            if local.utcoffset() != local.replace(fold=1).utcoffset():
                return error
            edges.append(local.astimezone(UTC).isoformat())
    return dict(
        result,
        start_inclusive=edges[0],
        end_exclusive=edges[1],
        period_id=digest([str(basis.request), basis.zone, *edges]),
    )


def calculate(expression: str, scale: int = 12, rounding: str = "half_up") -> dict:
    if (
        not 0 < len(expression) <= 512
        or type(scale) is not int
        or not 0 <= scale <= 12
        or rounding not in ("half_up", "half_even")
    ):
        return {"error": "invalid_expression"}
    raw = expression.translate(str.maketrans("−×÷", "-*/"))
    tokens = re.findall(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+|\S", raw)
    number = re.compile(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+")
    position = 0

    def consume(*values: str) -> str:
        nonlocal position
        if position < len(tokens) and tokens[position] in values:
            position += 1
            return tokens[position - 1]
        return ""

    def parse(level: int, depth: int) -> Decimal:
        nonlocal position
        if depth > 16:
            raise ValueError
        sign = consume("+", "-")
        if consume("("):
            value = parse(0, depth + 1)
            if not consume(")"):
                raise ValueError
        elif position < len(tokens) and number.fullmatch(tokens[position]):
            value = Decimal(tokens[position])
            position += 1
            if len(value.as_tuple().digits) > 34:
                raise ArithmeticError
        else:
            raise ValueError
        if sign == "-":
            value = -value
        if consume("%"):
            value /= 100
        while position < len(tokens):
            op = tokens[position]
            precedence = {"+": 1, "-": 1, "*": 2, "/": 2}.get(op, 0)
            if precedence <= level:
                break
            position += 1
            right = parse(precedence, depth)
            if op == "/" and not right:
                raise DivisionByZero
            value = {
                "+": value.__add__,
                "-": value.__sub__,
                "*": value.__mul__,
                "/": value.__truediv__,
            }[op](right)
        return value

    try:
        with localcontext() as ctx:
            ctx.prec = 34
            value = parse(0, 0)
            if position != len(tokens):
                raise ValueError
            rounded = value.quantize(
                Decimal(1).scaleb(-scale),
                rounding=ROUND_HALF_UP if rounding == "half_up" else ROUND_HALF_EVEN,
            )
            return {"result": format(rounded.normalize(), "f") if rounded else "0"}
    except DivisionByZero:
        return {"error": "division_by_zero"}
    except (ArithmeticError, DecimalException):
        return {"error": "precision_limit"}
    except ValueError:
        return {"error": "invalid_expression"}


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Period(Empty):
    expression: str = Field(max_length=256)


class Calculation(Period):
    expression: str = Field(max_length=512)
    scale: int = Field(default=12, ge=0, le=12)
    rounding: Literal["half_up", "half_even"] = "half_up"


def build_basic(key: str, basis: Basis) -> BaseTool:
    async def clock() -> str:
        return json.dumps(build_temporal_context(timezone=basis.zone), ensure_ascii=False)

    async def period(expression: str) -> str:
        return json.dumps(calendar_range(basis, expression), ensure_ascii=False)

    async def calculator(expression: str, scale: int = 12, rounding: str = "half_up") -> str:
        return json.dumps(calculate(expression, scale, rounding))

    reference = "회차가 예정된 시각이" if basis.scheduled else "요청을 접수한 시각이"
    fn, schema, summary = {
        "current_datetime": (clock, Empty, "현재 날짜와 요일, 시각을 확인합니다."),
        "resolve_relative_date": (
            period,
            Period,
            "내일, 지난주, 이번 달 같은 상대 날짜는 current_datetime 없이 이 도구로 바로 "
            f"확인합니다. {reference} 기준입니다. "
            "지난주 전체는 expression='지난주' 한 번으로 시작일과 종료일을 반환합니다.",
        ),
        "calculator": (
            calculator,
            Calculation,
            "단위와 통화가 같은 십진수의 사칙연산과 백분율을 계산합니다. "
            "증감률은 (새 값-기준값)/기준값*100입니다.",
        ),
    }[key]
    return RecoverySafeReadTool.from_function(
        coroutine=fn, args_schema=schema, name=key, description=summary
    )
