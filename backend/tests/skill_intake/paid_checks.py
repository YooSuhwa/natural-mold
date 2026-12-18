"""Manual acceptance only. Calls a paid provider with synthetic data."""

import os
from decimal import Decimal

import pytest

from app.config import settings
from tests.skill_intake.gateway_worker import check_worker


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("scenario", ["normal", "queued_cancel", "inflight_cancel", "lost_worker"])
async def test_worker_receipts(client, db, tmp_path, monkeypatch, scenario):
    if os.getenv("D_LIVE_PAID") != "synthetic-only" or not settings.skill_evaluation_litellm_origin:
        raise RuntimeError("Requires an approved test origin and paid run")
    assert os.environ["MOLDY_DISABLE_ENV_FILE"] == "true"
    assert settings.skill_evaluation_litellm_call_max_usd == Decimal("0.00330")
    origin = settings.skill_evaluation_litellm_origin
    assert origin + "/v1" == os.environ["LITELLM_BASE_URL"].rstrip("/")
    await check_worker(
        client,
        db,
        tmp_path,
        monkeypatch,
        scenario,
        origin,
        os.environ["LITELLM_API_KEY"],
        os.getenv("D_RECEIPT_PATH"),
    )
