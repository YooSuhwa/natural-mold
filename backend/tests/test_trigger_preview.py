from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient


@pytest.mark.parametrize("zone", ["Asia/Seoul", "UTC"])
@pytest.mark.parametrize("weekday", range(7))
def test_preview_matches_scheduler(zone, weekday):
    from app.services.trigger_schedule_service import preview_cron

    target = datetime(2030, 1, 7 + weekday, 9, tzinfo=ZoneInfo(zone))
    for day in [str(weekday), ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][weekday]]:
        for delta in [-1, 0, 1]:
            now = target + timedelta(seconds=delta)
            assert preview_cron(f"0 9 * * {day}", zone, now=now) == [
                target + timedelta(weeks=i + (delta > 0)) for i in range(3)
            ]


async def test_preview_enforces_current_minimum(client: AsyncClient, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "trigger_min_interval_minutes", 15)
    for expr, code in [("*/14 * * * *", 422), ("*/15 * * * *", 200), ("invalid", 422)]:
        result = await client.get(
            "/api/triggers/preview", params={"expression": expr, "timezone": "Asia/Seoul"}
        )
        assert result.status_code == code
        if code == 200:
            assert result.json()["minimum_minutes"] == 15
            assert len(result.json()["next_runs"]) == 3
    monkeypatch.setattr(settings, "trigger_min_interval_minutes", 22)
    assert (await client.get("/api/triggers/preview")).json()["minimum_minutes"] == 22
