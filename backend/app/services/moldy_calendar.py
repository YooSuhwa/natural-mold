from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from apscheduler.triggers.base import BaseTrigger

BASE = "https://www.googleapis.com/calendar/v3"


def _instant(day: date, at: time, zone: ZoneInfo) -> datetime:
    wall = datetime.combine(day, at).replace(fold=0)
    for _ in range(1441):
        value = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if value.astimezone(zone).replace(tzinfo=None) == wall:
            return value
        wall += timedelta(minutes=1)
    raise ValueError("Invalid local time")


def next_firing(after: datetime, timezone: str, at: time, weekdays: bool) -> datetime:
    if after.tzinfo is None or at.tzinfo is not None or at.second or at.microsecond:
        raise ValueError("Expected an aware timestamp and local hour and minute")
    zone = ZoneInfo(timezone)
    day = after.astimezone(zone).date()
    for offset in range(8):
        candidate = day + timedelta(days=offset)
        if weekdays and candidate.weekday() >= 5:
            continue
        result = _instant(candidate, at, zone)
        if result > after.astimezone(UTC):
            return result
    raise ValueError("No next firing")


@dataclass(frozen=True)
class Event:
    start: datetime
    end: datetime
    all_day: bool
    summary: str | None


@dataclass(frozen=True)
class CalendarDay:
    status: Literal["ok", "empty", "partial", "unavailable", "reconnect"]
    entries: tuple[Event, ...] = ()


def boundary(part: object, zone: ZoneInfo) -> tuple[datetime, bool]:
    if not isinstance(part, dict):
        raise ValueError
    if "date" in part:
        return _instant(date.fromisoformat(part["date"]), time.min, zone), True
    value = datetime.fromisoformat(part["dateTime"])
    if value.tzinfo is None:
        raise ValueError
    return value.astimezone(UTC), False


def parse_event(item: object, start: datetime, end: datetime, zone: ZoneInfo) -> Event | None:
    if not isinstance(item, dict):
        raise ValueError
    if item.get("status") == "cancelled":
        return None
    begins, all_day = boundary(item.get("start"), zone)
    finishes, whole = boundary(item.get("end"), zone)
    if begins >= finishes or all_day != whole:
        raise ValueError
    if begins >= end or finishes <= start:
        return None
    title = item.get("summary")
    if item.get("visibility", "default") not in {"default", "public"} or not isinstance(title, str):
        title = None
    return Event(begins, finishes, all_day, title[:240] if title else None)


async def day_events(
    client: httpx.AsyncClient, calendar_id: str, day: date, timezone: str
) -> CalendarDay:
    if not calendar_id or calendar_id in {".", ".."}:
        raise ValueError
    url = f"{BASE}/calendars/{quote(calendar_id, safe='')}/events"
    zone = ZoneInfo(timezone)
    start = _instant(day, time.min, zone)
    end = _instant(day + timedelta(days=1), time.min, zone)
    params = {
        "singleEvents": "true",
        "showDeleted": "false",
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "timeZone": timezone,
        "orderBy": "startTime",
        "fields": "nextPageToken,items(id,status,visibility,summary,start,end)",
        "maxResults": "250",
    }
    events: dict[str, Event] = {}
    seen = set()
    incomplete = False
    for _ in range(100):
        try:
            response = await client.get(url, params=params, follow_redirects=False)
            if response.status_code in (401, 403):
                return CalendarDay("reconnect")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError
        except (httpx.HTTPError, ValueError):
            return CalendarDay("partial" if seen else "unavailable", tuple(events.values()))
        for item in payload["items"]:
            try:
                event = parse_event(item, start, end, zone)
                if event is not None:
                    key = item["id"]
                    if not isinstance(key, str) or not key:
                        raise ValueError
                    events[key] = event
            except (ValueError, TypeError, KeyError, OverflowError):
                incomplete = True
        token = payload.get("nextPageToken")
        if token is None:
            return CalendarDay(
                "partial" if incomplete else "ok" if events else "empty", tuple(events.values())
            )
        if not token or not isinstance(token, str) or token in seen:
            break
        seen.add(token)
        params["pageToken"] = token
    return CalendarDay("partial", tuple(events.values()))


@dataclass(frozen=True)
class BriefingTimer(BaseTrigger):
    timezone: str
    local_time: str
    weekdays: bool

    def get_next_fire_time(self, previous_fire_time: datetime | None, now: datetime) -> datetime:
        after = previous_fire_time or (now.astimezone(UTC) - timedelta(microseconds=1))
        return next_firing(after, self.timezone, time.fromisoformat(self.local_time), self.weekdays)
