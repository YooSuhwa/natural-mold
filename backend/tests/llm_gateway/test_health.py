from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
from app.llm_gateway.health import RouteHealth
from tests.conftest import TestSession

START = datetime(2026, 1, 1, tzinfo=UTC)


def route(name: str = "model") -> Route:
    return Route("openai", name, "", credential_id=uuid4())


@pytest.fixture
def health(db: AsyncSession) -> RouteHealth:
    return RouteHealth(TestSession)


async def open_route(health: RouteHealth, target: Route, kind: LLMErrorKind) -> None:
    for _ in range(5):
        assert await health.select([target], now=START)
        await health.record(target, Failure(kind), now=START)


@pytest.mark.parametrize("kind", [LLMErrorKind.CONNECT, LLMErrorKind.SERVER, LLMErrorKind.TIMEOUT])
async def test_endpoint_failure_skips_same_model_at_same_address(
    health: RouteHealth, kind: LLMErrorKind
) -> None:
    first, same_endpoint, other = route(), route(), route("other")
    await open_route(health, first, kind)
    shown = await health.statuses([first, same_endpoint, other])
    assert [s.live_state for s in shown] == ["open", "open", "closed"]
    assert shown[0].open_until == START + timedelta(seconds=60)
    selection = await health.select([first, same_endpoint, other], now=START)
    assert selection and selection.index == 2 and not selection.once


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        (LLMErrorKind.AUTH, 401),
        (LLMErrorKind.AUTH, 403),
        (LLMErrorKind.RATE_LIMIT, 429),
        (LLMErrorKind.QUOTA, 429),
    ],
)
async def test_key_failure_only_blocks_that_credential(
    health: RouteHealth, kind: LLMErrorKind, status: int
) -> None:
    first, other = route(), route()
    for _ in range(5):
        await health.record(first, Failure(kind, status=status), now=START)
    selection = await health.select([first, other], now=START)
    assert selection and selection.index == 1
    assert (await health.statuses([other]))[0].last_error_kind is None
    assert (await health.statuses([first]))[0].last_error_kind == kind


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        (LLMErrorKind.GATEWAY, 503),
        (LLMErrorKind.QUOTA, 400),
        (LLMErrorKind.BAD_REQUEST, 400),
        (LLMErrorKind.REFUSAL, None),
        (LLMErrorKind.DENIED, 403),
    ],
)
async def test_ignored_errors_never_exclude(
    health: RouteHealth, kind: LLMErrorKind, status: int | None
) -> None:
    first = route()
    for _ in range(5):
        await health.record(first, Failure(kind, status=status), now=START)
    assert (await health.statuses([first]))[0].live_state == "closed"


async def test_window_and_backoff_recover_with_one_probe(health: RouteHealth) -> None:
    first, other = route(), route("next")
    for _ in range(4):
        await health.record(first, Failure(LLMErrorKind.SERVER), now=START)
    now = START + timedelta(minutes=5)
    await health.record(first, Failure(LLMErrorKind.SERVER), now=now)
    assert (await health.statuses([first]))[0].live_state == "closed"
    for _ in range(4):
        await health.record(first, Failure(LLMErrorKind.SERVER), now=now)
    forced = await health.select([first], now=now)
    assert forced and forced.index == 0 and forced.once
    now += timedelta(seconds=60)
    for seconds in [120, 240, 480, 600, 600]:
        probe = await health.select([first, other], now=now)
        assert probe and probe.index == 0 and probe.once
        assert (await health.statuses([first]))[0].live_state == "half_open"
        follower = await health.select([first, other], now=now)
        assert follower and follower.index == 1
        await health.record(first, Failure(LLMErrorKind.SERVER), probe=probe, now=now)
        now += timedelta(seconds=seconds)
        assert (await health.statuses([first]))[0].open_until == now
    first_try = await health.select([first, other], now=now)
    now += timedelta(seconds=30)
    next_try = await health.select([first, other], now=now)
    assert first_try and next_try and next_try.index == 0 and next_try.once
    await health.record(first, None, probe=first_try, now=now)
    assert (await health.statuses([first]))[0].live_state == "half_open"
    await health.record(first, None, probe=next_try, now=now)
    status = (await health.statuses([first]))[0]
    assert status.live_state == "closed" and status.last_error_kind is None
    selected = await health.select([first, other], now=now)
    assert selected and selected.index == 0 and not selected.once


async def test_off_preserves_existing_health(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, other = route(), route("other")
    await open_route(health, first, LLMErrorKind.AUTH)
    monkeypatch.setattr(settings, "llm_route_health_enabled", False)
    choice = await health.select([first, other], now=START)
    assert choice and choice.index == 0 and not choice.once
    await health.record(first, None, now=START)
    monkeypatch.setattr(settings, "llm_route_health_enabled", True)
    choice = await health.select([first, other], now=START)
    assert choice and choice.index == 1


async def test_chat_skips_excluded_key_and_recovers_by_forced_send(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from langchain.agents import create_agent

    from app.llm_gateway.middleware import RouteFallbackMiddleware
    from tests.llm_gateway import fakes

    first = fakes.route(credential_id=uuid4())
    other = replace(first, credential_id=uuid4(), api_key="fixture-company-b")
    for _ in range(5):
        await health.record(first, Failure(LLMErrorKind.AUTH, status=401))
    wire = fakes.Provider("ok").install(monkeypatch)
    main = fakes.model(route_=first, health=health)
    backup = fakes.model(route_=other, health=health)
    agent = create_agent(
        main, middleware=[RouteFallbackMiddleware([backup])], checkpointer=InMemorySaver()
    )
    await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        {"configurable": {"thread_id": str(uuid4())}},
        durability="sync",
    )
    assert wire.sent[-1][2]["authorization"] == "Bearer fixture-company-b"
    for _ in range(5):
        await health.record(other, Failure(LLMErrorKind.AUTH, status=403))
    wire.script = [503, "not yet"]
    with pytest.raises(Exception, match="busy"):
        await agent.ainvoke(
            {"messages": [HumanMessage(content="hi")]},
            {"configurable": {"thread_id": str(uuid4())}},
            durability="sync",
        )
    assert wire.sent[-1][2]["authorization"] == "Bearer " + first.api_key
    assert [s.live_state for s in await health.statuses([first, other])] == ["open", "open"]
    wire.script = ["ok"]
    await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        {"configurable": {"thread_id": str(uuid4())}},
        durability="sync",
    )
    assert [s.live_state for s in await health.statuses([first, other])] == ["closed", "open"]


async def test_chat_failure_opens_on_the_fifth_send_and_moves_to_next_model(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain.agents import create_agent

    from app.llm_gateway.middleware import RouteFallbackMiddleware
    from tests.llm_gateway import fakes

    first = fakes.route(credential_id=uuid4())
    other = fakes.route("anthropic", credential_id=uuid4())
    for _ in range(4):
        await health.record(first, Failure(LLMErrorKind.SERVER, status=500))
    wire = fakes.Provider(503, "ok").install(monkeypatch)
    main = fakes.model(route_=first, health=health)
    backup = fakes.model("anthropic", route_=other, health=health)
    agent = create_agent(
        main, middleware=[RouteFallbackMiddleware([backup])], checkpointer=InMemorySaver()
    )
    await agent.ainvoke(
        {"messages": [HumanMessage(content="hi")]},
        {"configurable": {"thread_id": str(uuid4())}},
        durability="sync",
    )
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]
    assert [s.live_state for s in await health.statuses([first, other])] == ["open", "closed"]


async def test_nonchat_only_probes_one_route_even_when_busy(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.llm_gateway import fakes

    first = fakes.route(credential_id=uuid4())
    for _ in range(5):
        await health.record(first, Failure(LLMErrorKind.RATE_LIMIT, status=429))
    wire = fakes.Provider(503, "not yet").install(monkeypatch)
    model = fakes.model(route_=first, health=health)
    with pytest.raises(Exception, match="busy"):
        await model.ainvoke("hi")
    assert wire.hosts == ["openai.example.test"]
