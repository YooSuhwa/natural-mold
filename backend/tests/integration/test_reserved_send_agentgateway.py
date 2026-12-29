"""A paid attempt through agentgateway itself and the authorization server's own process.

The provider is a bare socket here: it counts its connections and can end an answer anywhere.
``test_llm_agentgateway.py`` says how to set ``AGENTGATEWAY_BIN``.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from sqlalchemy import select, update

from app.config import settings
from app.llm_authz.contract import REASON, UPSTREAM, VERDICT
from app.llm_authz.tokens import issue_token
from app.llm_gateway import adapters, transports
from app.llm_gateway.reserved import ReservedSendUsed
from app.models.credential import Credential
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.spend_event import SpendEvent
from app.services import system_credential_resolver
from app.skills.intake import evaluation_send
from app.skills.intake.evaluation import CRITERIA
from app.skills.intake.evaluation_send import LlmGateway
from tests.conftest import TestSession
from tests.integration.agent_evaluation_lane import agent_lane as agent_lane
from tests.integration.test_agent_evaluation_revocation_pg import run_agent
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.llm_gateway.live import BINARY, Stack, live_stack

pytestmark = pytest.mark.skipif(not BINARY, reason="AGENTGATEWAY_BIN is not set")
CHAT_MODEL, RAW_CLIENT = transports.chat_model, adapters.outbound_http_client
JSON = "content-type: application/json"
REFUSAL = b'{"error": {"message": "from the provider", "type": "x"}}'
FORGED = (f"{VERDICT}: denied", f"{REASON}: run_ended", f"{UPSTREAM}: ")

type End = Callable[[bytes], bytes]


class Seen(NamedTuple):
    """What reached the provider, and the status that came back to the worker."""

    connections: int
    requests: int
    status: int | None


def http(status: int, body: bytes, *headers: str) -> bytes:
    lines = (f"HTTP/1.1 {status} X", f"content-length: {len(body)}", JSON, *headers, "", "")
    return "\r\n".join(lines).encode() + body


def whole(answer: bytes) -> bytes:
    return http(200, answer)


def cut(_: bytes) -> bytes:
    return b""


def refusing(status: int, *headers: str, body: bytes = REFUSAL) -> End:
    return lambda _: http(status, body, *headers)


@dataclass
class Provider:
    """Answers as ``ends`` says, one per request, then in full. A broken answer ends its line."""

    connections: int = 0
    asked: list[tuple[dict[str, str], dict[str, Any]]] = field(default_factory=list)
    ends: list[End | None] = field(default_factory=list)
    holding: asyncio.Event = field(default_factory=asyncio.Event)

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                headers = dict(line.split(": ", 1) for line in head.splitlines()[1:] if line)
                body = json.loads(await reader.readexactly(int(headers["content-length"])))
                self.asked.append((headers, body))
                end = self.ends.pop(0) if self.ends else whole
                if end is None:
                    self.holding.set()
                    await reader.read()
                    return
                writer.write(end(self._answer(body)))
                await writer.drain()
                if end is not whole:
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    @staticmethod
    def _answer(body: dict[str, Any]) -> bytes:
        grade = json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1})
        text = "one" if body["messages"][0]["content"].startswith("Answer") else grade
        choice = {"index": 0, "finish_reason": "stop"}
        reply = {
            "id": "c",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [choice | {"message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }
        return json.dumps(reply).encode()


@dataclass
class Paid:
    evaluate: Callable[[], Awaitable[None]]
    provider: Provider
    listening: asyncio.Server
    stack: Stack
    sends: list[dict[str, Any]] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)
    before_send: Callable[[], Awaitable[None]] | None = None

    async def broken(self) -> tuple[Seen, Attempt, str]:
        """Run an evaluation whose first call fails, and read how its only attempt ended."""
        provider, sends = self.provider, len(self.sends)
        connections, asked = provider.connections, len(provider.asked)
        await self.evaluate()
        assert len(self.sends) == sends + 1
        [*_, (attempt, hold)] = await ledger()
        connections = provider.connections - connections
        seen = Seen(connections, len(provider.asked) - asked, attempt.http_status)
        return seen, attempt, hold

    async def assert_no_send_repeats(self) -> None:
        """Neither an attempt nor its token opens a second send."""

        async def again(guard: Any) -> None:
            await guard.send(lambda: pytest.fail("the attempt was opened again"))

        before = len(self.provider.asked), self.provider.connections
        for send in self.sends:
            with pytest.raises(ReservedSendUsed):
                await LlmGateway().send(**send | {"call": again})
        async with httpx.AsyncClient(base_url=self.stack.url) as client:
            for send, token in zip(self.sends, self.tokens, strict=True):
                refused = await client.post(
                    "/openai/v1/chat/completions",
                    headers={"authorization": f"Bearer {token}"},
                    json={"model": send["route"].model_name, "messages": []},
                )
                assert (refused.status_code, refused.headers[REASON]) == (403, "token_used")
        assert (len(self.provider.asked), self.provider.connections) == before


async def ledger() -> list[tuple[Attempt, str]]:
    """Every attempt in order, with the state of its reservation."""
    query = select(Attempt, Reservation.state).join(
        Reservation, Reservation.effect_id == Attempt.effect_id
    )
    async with TestSession() as db:
        rows = await db.execute(query.order_by(Attempt.started_at))
        return [(attempt, state) for attempt, state in rows]


async def holds() -> Counter[str]:
    async with TestSession() as db:
        return Counter(await db.scalars(select(Reservation.state)))


async def charged() -> list[Any]:
    """The attempt behind every cost event."""
    links = select(ChargeLink.attempt_id).join(
        SpendEvent, SpendEvent.event_id == ChargeLink.spend_event_id
    )
    async with TestSession() as db:
        events = (await db.scalars(select(SpendEvent.event_id))).all()
        attempts = list(await db.scalars(links))
    assert len(attempts) == len(events)
    return attempts


@pytest.fixture(params=["answer", "agent"])
def evaluation(request: pytest.FixtureRequest) -> tuple[str, Callable[[], Awaitable[None]]]:
    """The app's database address and one evaluation of either kind, from its quote to its end."""
    agent = request.param == "agent"
    lane = request.getfixturevalue("agent_lane" if agent else "lane")
    number = count()

    async def evaluate() -> None:
        if agent:
            await run_agent(lane, await lane.submit())
        else:
            await lane.run(await lane.queue(f"case {next(number)}"))

    url = lane.sessions.kw["bind"].url
    return url.render_as_string(hide_password=False), evaluate


@pytest.fixture
async def paid(
    evaluation: tuple[str, Callable[[], Awaitable[None]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Paid]:
    database_url, evaluate = evaluation
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "t" * 48)
    monkeypatch.setattr(transports, "chat_model", CHAT_MODEL)
    monkeypatch.setattr(adapters, "outbound_http_client", RAW_CLIENT)
    monkeypatch.setattr(
        system_credential_resolver,
        "open_values",
        lambda *_: pytest.fail("the worker opened the key"),
    )
    provider = Provider()
    listening = await asyncio.start_server(provider.serve, "127.0.0.1", 0)
    port = listening.sockets[0].getsockname()[1]
    folder = tmp_path / "gateway"
    folder.mkdir()
    async with listening, live_stack(folder, database_url, upstream=port) as stack:
        monkeypatch.setattr(settings, "llm_agentgateway_url", stack.url)
        ready = Paid(evaluate, provider, listening, stack)

        class Noted(LlmGateway):
            async def send(self, **send: Any) -> Any:
                ready.sends.append(send)
                if ready.before_send is not None:
                    await ready.before_send()
                return await super().send(**send)

        async def issue(*call: Any) -> str:
            ready.tokens.append(await issue_token(*call))
            return ready.tokens[-1]

        monkeypatch.setattr(evaluation_send, "gateway", Noted())
        monkeypatch.setattr(evaluation_send, "issue_token", issue)
        yield ready


async def test_each_attempt_is_sent_once_and_charged_once(paid: Paid) -> None:
    await paid.evaluate()

    rows = await ledger()
    attempts = [attempt for attempt, _ in rows]
    assert attempts and len(paid.provider.asked) == len(attempts)
    assert {(a.transport, a.outcome, hold) for a, hold in rows} == {
        ("agentgateway", "completed", "settled")
    }
    assert all(a.token_used_at for a in attempts)
    assert {(a.tokens_in, a.tokens_out) for a in attempts} == {(50, 10)}
    assert Counter(await charged()) == {a.attempt_id: 1 for a in attempts}
    assert set(await holds()) == {"settled", "released"}
    for (headers, _), token in zip(paid.provider.asked, paid.tokens, strict=True):
        assert headers["authorization"] in ("Bearer sk-test", "Bearer synthetic-example-runner")
        assert token not in str(headers) and "x-moldy" not in str(headers)

    await paid.assert_no_send_repeats()
    assert len(await charged()) == len(attempts)


async def test_an_end_that_may_hide_a_charge_keeps_the_hold(paid: Paid) -> None:
    """agentgateway asks once, however the answer ends. A provider that is down looks like one that
    answered 503, and one that copies Moldy's refusals is not believed."""
    ends: dict[str, End] = {
        "kept connection closes": cut,
        "closes before the headers": cut,
        "closes in the body": lambda answer: whole(answer)[:-20],
        "500": refusing(500),
        "503": refusing(503, "retry-after: 0"),
        "429": refusing(429, "retry-after: 0"),
        "copied refusal": refusing(403, *FORGED),
        "copied outage": refusing(503, *FORGED, body=b"authorization failed"),
    }
    await paid.evaluate()
    before = await charged()
    seen: dict[str, Seen] = {}
    for name, end in ends.items():
        paid.provider.ends = [end]
        seen[name], attempt, hold = await paid.broken()
        assert (attempt.outcome, hold) == ("unknown", "unknown"), name
    paid.listening.close()
    seen["refuses connections"], attempt, hold = await paid.broken()
    assert (attempt.outcome, hold) == ("unknown", "unknown")

    assert seen == {
        "kept connection closes": (0, 1, 503),
        "closes before the headers": (1, 1, 503),
        "closes in the body": (1, 1, 502),
        "500": (1, 1, 500),
        "503": (1, 1, 503),
        "429": (1, 1, 429),
        "copied refusal": (1, 1, 403),
        "copied outage": (1, 1, 503),
        "refuses connections": (0, 0, 503),
    }
    assert (await holds())["unknown"] == len(seen)
    assert await charged() == before
    await paid.assert_no_send_repeats()


async def test_a_gateway_that_dies_during_the_answer_keeps_the_hold(paid: Paid) -> None:
    paid.provider.ends = [None]
    running = asyncio.ensure_future(paid.broken())
    async with asyncio.timeout(60):
        await paid.provider.holding.wait()
        paid.stack.gateway.kill()
        seen, attempt, hold = await running

    assert seen == (1, 1, None)
    assert (attempt.outcome, hold) == ("unknown", "unknown")
    assert not await charged()


async def test_a_send_stopped_before_the_provider_gives_its_hold_back(paid: Paid) -> None:
    async def credential(status: str) -> None:
        async with TestSession() as db:
            await db.execute(update(Credential).values(status=status))
            await db.commit()

    async def refuse() -> None:
        await credential("revoked")

    async def stop(process: asyncio.subprocess.Process) -> None:
        process.kill()
        await process.wait()

    seen = {}
    for name, before_send in {
        "refused": refuse,
        "authorization server down": lambda: stop(paid.stack.authz),
        "agentgateway down": lambda: stop(paid.stack.gateway),
    }.items():
        paid.before_send = before_send
        reached, attempt, hold = await paid.broken()
        assert (attempt.outcome, attempt.token_used_at, hold) == ("canceled", None, "released")
        seen[name] = (*reached, attempt.error_kind)
        await credential("active")

    assert seen == {
        "refused": (0, 0, 403, "auth"),
        "authorization server down": (0, 0, 503, "gateway"),
        "agentgateway down": (0, 0, None, "gateway"),
    }
    assert set(await holds()) == {"released"} and not await charged()
