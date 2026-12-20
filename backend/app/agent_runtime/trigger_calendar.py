"""Freeze the occurrence in the firing job and the accepted run, including on retry."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.config import settings

_firing = ContextVar[dict[str, Any] | None]("trigger_calendar", default=None)


def capture(
    instant: datetime | None, config: dict[str, Any], *, manual: bool = False
) -> dict[str, Any] | None:
    briefing = config.get("moldy_calendar_v1")
    if (not settings.basic_tools_v2 and not briefing) or instant is None:
        return None
    if instant.utcoffset() is None:
        raise ValueError("The occurrence must include its UTC offset")
    return {
        **({"revision": briefing["revision"]} if isinstance(briefing, dict) else {}),
        "instant": instant.astimezone(UTC).isoformat(),
        "timezone": ZoneInfo(config.get("timezone") or "Asia/Seoul").key,
        "calculator": not settings.calculator_disabled,
        "source": "manual" if manual else "scheduled",
    }


@contextmanager
def firing_scope(calendar: dict[str, Any] | None):
    token = _firing.set(calendar)
    try:
        yield
    finally:
        _firing.reset(token)


def job_clock() -> dict[str, Any]:
    calendar = _firing.get()
    return {"calendar": calendar} if calendar else {}


def run_clock(run_id: UUID) -> dict[str, Any]:
    calendar = _firing.get()
    if calendar is None:
        return {}
    instant = datetime.fromisoformat(calendar["instant"])
    if instant.utcoffset() is None or not isinstance(calendar["calculator"], bool):
        raise ValueError("Invalid trigger calendar")
    return {
        "basic_tools_v2": [
            str(run_id),
            instant.astimezone(UTC).isoformat(),
            ZoneInfo(calendar["timezone"]).key,
            calendar["calculator"],
            calendar["source"],
        ]
    }
