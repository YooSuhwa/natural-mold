"""One paid attempt leaves once on PostgreSQL, under the row security of the app's own login."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

import httpx
import pytest
from sqlalchemy import select, text

from app.database import tenant_session
from app.hooks.base import ModelCharge
from app.llm_gateway import transports
from app.llm_gateway.reserved import ReservedSendChanged, ReservedSendUsed
from app.models.execution_contract import Attempt, Reservation
from app.services import system_credential_resolver
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import evaluation_send
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.evaluation_send import LlmGateway
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.test_skill_evaluation_workers_pg import Lane
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.skill_intake.send_paths import LocalGateway, send_through

type Asked = dict[str, Any]

MODEL = transports.chat_model


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Asked]:
    """Every send that the evaluation asked for, so a test can ask for it again."""
    sends: list[Asked] = []

    class Noted(LlmGateway):
        async def send(self, **send: Any) -> Any:
            sends.append(send)
            return await super().send(**send)

    monkeypatch.setattr(evaluation_send, "gateway", Noted())
    return sends


@pytest.fixture
def agentgateway(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> LocalGateway:
    async def model(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        lane.calls.append(system.split()[0])
        grade = json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1})
        message = {
            "role": "assistant",
            "content": "one" if system.startswith("Answer") else grade,
        }
        reply = {
            "id": "chat",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }
        return httpx.Response(200, json=reply)

    gateway = LocalGateway(monkeypatch, model, maker=lane.sessions)
    send_through(monkeypatch, gateway.handler)
    monkeypatch.setattr(transports, "chat_model", MODEL)
    monkeypatch.setattr(
        system_credential_resolver,
        "open_values",
        lambda *_: pytest.fail("the worker opened the key"),
    )
    return gateway


async def waiting(count: int) -> None:
    """Until ``count`` sessions of this database wait for a lock."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(30), TestSession() as db:
        while await db.scalar(query) < count:
            await db.rollback()
            await asyncio.sleep(0.01)


async def states(table: type[Any], column: Any) -> list[Any]:
    async with TestSession() as db:
        return list(await db.scalars(select(column).select_from(table)))


async def test_two_openers_of_one_attempt_send_it_once(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused: list[BaseException] = []

    class Twice(LlmGateway):
        async def send(self, **send: Any) -> Any:
            attempt = select(Attempt).where(Attempt.attempt_id == send["reserved"].attempt_id)
            async with TestSession() as holder:
                await holder.execute(attempt.with_for_update())
                both = [asyncio.create_task(LlmGateway().send(**send)) for _ in range(2)]
                await waiting(2)
            results = await asyncio.gather(*both, return_exceptions=True)
            refused.extend(item for item in results if isinstance(item, ReservedSendUsed))
            [answer] = [item for item in results if item not in refused]
            return answer

    monkeypatch.setattr(evaluation_send, "gateway", Twice())
    job = await lane.queue()
    await lane.run(job)
    assert await lane.poll(job) == "completed"
    assert len(refused) == 2
    await lane.check(2, 1)


async def test_a_restarted_worker_never_repeats_an_open_attempt(
    lane: Lane, asked: list[Asked], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Crash(BaseException):
        pass

    async def crash(_: Any) -> None:
        lane.calls.append("lost")
        raise Crash

    monkeypatch.setattr(lane, "ainvoke", crash)
    job = await lane.queue()
    with pytest.raises(Crash):
        await lane.run(job)
    [send] = asked
    with pytest.raises(ReservedSendUsed):
        await LlmGateway().send(**send)
    assert await SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) == 1
    with pytest.raises(ReservedSendUsed):
        await LlmGateway().send(**send)
    assert await lane.poll(job) == "failed"
    await lane.check(0, 2, 1)


async def test_a_cancel_that_commits_first_stops_the_send(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped: list[Asked] = []

    class Late(LlmGateway):
        async def send(self, **send: Any) -> Any:
            stopped.append(send)
            await lane.cancel(job)
            with pytest.raises(ReservedSendChanged) as error:
                await super().send(**send)
            raise error.value

    monkeypatch.setattr(evaluation_send, "gateway", Late())
    job = await lane.queue()
    await lane.run(job)
    assert await lane.poll(job) == "cancelled"
    with pytest.raises(ReservedSendUsed):
        await LlmGateway().send(**stopped[0])
    assert not lane.calls
    assert await states(Attempt, Attempt.outcome) == ["canceled"]
    assert set(await states(Reservation, Reservation.state)) == {"released"}


async def test_the_authorization_server_opens_the_key_once_for_each_attempt(
    lane: Lane, asked: list[Asked], agentgateway: LocalGateway
) -> None:
    job = await lane.queue()
    await lane.run(job)
    assert await lane.poll(job) == "completed"
    assert agentgateway.verdicts == ["allowed", "allowed"]
    assert None not in await states(Attempt, Attempt.token_used_at)
    await lane.check(2, 1)

    async def receipt(attempt: UUID, slot: str) -> None:
        """The provider's receipt arrives again."""
        day = datetime.now(UTC).date()
        charge = ModelCharge(uuid5(attempt, "model"), 50, 10, 0.00007, None, day)
        async with tenant_session(unit_context(TEST_USER_ID), maker=lane.sessions) as db:
            await reconcile(db, attempt, Evidence("charged", slot), (Line.measured(charge),))
            await db.commit()

    for send in asked:
        with pytest.raises(ReservedSendUsed):
            await LlmGateway().send(**send)
        held = send["reserved"]
        await asyncio.gather(*(receipt(held.attempt_id, held.slot) for _ in range(2)))
    assert agentgateway.verdicts == ["allowed", "allowed"]
    await lane.check(2, 1)
