"""Opt-in real gateway test with a disposable PostgreSQL lane and competing workers."""

import asyncio
import os
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import ChargeLink
from app.models.spend_event import SpendEvent
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import evaluation_gateway, paid
from tests.conftest import TestSession
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.skill_intake.gateway_worker import register_gateway, verify_headers

# The existing lane normally replaces this provider with a local fake.
real_provider = paid.provider


@pytest.fixture(autouse=True)
def isolated_paid_run():
    url = make_url(os.environ["INTEGRATION_DATABASE_URL"])
    assert url.host == "127.0.0.1" and (url.database or "").endswith("_abcd_d")
    assert os.environ["MOLDY_DISABLE_ENV_FILE"] == "true"

    origin = settings.skill_evaluation_litellm_origin
    assert os.environ.get("D_LIVE_PAID") == "synthetic-only" and origin
    assert origin + "/v1" == os.environ["LITELLM_BASE_URL"].rstrip("/")
    assert settings.skill_evaluation_litellm_call_max_usd == Decimal("0.00330")


async def test_real_worker_race(lane, monkeypatch):
    origin = settings.skill_evaluation_litellm_origin
    assert origin
    async with TestSession() as db:
        await register_gateway(db, origin, os.environ["LITELLM_API_KEY"])
    monkeypatch.setattr(paid, "provider", real_provider)
    verify_headers(monkeypatch, "postgres", os.getenv("D_RECEIPT_PATH"))
    original = evaluation_gateway.Gateway.ainvoke

    async def observe(self, messages):
        receipt = await original(self, messages)
        lane.calls.append(receipt)
        if len(lane.calls) == 1:
            lane.entered.set()
            await asyncio.wait_for(lane.release.wait(), 15)
        return receipt

    monkeypatch.setattr(evaluation_gateway.Gateway, "ainvoke", observe)
    job = await lane.queue("연습 27. 숫자 1을 영어 단어 하나로만 답해 줘.", copies=3)
    lane.release.clear()
    task = asyncio.create_task(lane.run(job))
    try:
        await asyncio.wait_for(lane.entered.wait(), 40)
        await asyncio.wait_for(lane.run(job), 5)
        assert await SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) == 0
        assert await lane.poll(job) == "grading"
    finally:
        lane.release.set()
        await task
    assert await lane.poll(job) == "completed"
    await lane.run(job)
    assert len(lane.calls) in (2, 3)
    completed = len(lane.calls)
    await lane.check(completed, 3 - completed)

    # Cancel after the HTTP body was sent, before reading the real gateway response.
    cancel_job = await lane.queue("연습 27. 알파벳의 첫 글자 하나만 답해 줘.")
    sent = asyncio.Event()
    send = httpx.AsyncClient.send

    async def trace(event, info):
        if event.endswith(".send_request_body.complete"):
            assert not sent.is_set()
            sent.set()
            await lane.cancel(cancel_job)
            assert await lane.poll(cancel_job) == "cancelled"

    async def traced_send(self, request, **kwargs):
        if str(request.url) == origin + "/v1/chat/completions":
            request.extensions["trace"] = trace
        return await send(self, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", traced_send)
    await lane.run(cancel_job)
    assert sent.is_set() and await lane.poll(cancel_job) == "cancelled"
    await lane.run(cancel_job)
    assert await SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) == 0
    assert len(lane.calls) == completed + 1
    await lane.check(completed + 1, 5 - completed)
    async with TestSession() as db:
        daily = list(await db.scalars(select(DailySpendUser)))
        assert sum(row.request_count for row in daily) == len(lane.calls)
        assert sum(row.total_cost_usd for row in daily) == sum(r.charged for r in lane.calls)
        for r in lane.calls:
            ref = r.reference(origin + "/v1") + "//"
            link = (await db.scalars(select(ChargeLink).filter_by(evidence_ref=ref))).one()
            event = (await db.scalars(select(SpendEvent).filter_by(event_id=link.event_id))).one()
            assert event.cost_usd == link.amount == r.charged
            assert event.tokens_in == r.usage_metadata["input_tokens"]
            assert event.tokens_out == r.usage_metadata["output_tokens"]
