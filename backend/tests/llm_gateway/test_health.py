from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
from app.llm_gateway.health import RouteHealth, scopes
from app.models.llm_route import LlmRouteHealth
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


@pytest.mark.parametrize(
    ("failure", "next_index"),
    [(Failure(LLMErrorKind.SERVER, status=503), 2), (Failure(LLMErrorKind.AUTH, status=401), 1)],
)
async def test_five_recent_failures_across_the_old_window_boundary(
    health: RouteHealth, failure: Failure, next_index: int
) -> None:
    first, same_endpoint, other = route(), route(), route("other")
    for second in (0, 297, 298, 299, 300):
        assert not await health.record(first, failure, now=START + timedelta(seconds=second))
    assert (await health.statuses([first]))[0].live_state == "closed"

    now = START + timedelta(seconds=301)
    assert await health.record(first, failure, now=now)
    status = (await health.statuses([first]))[0]
    assert status.live_state == "open" and status.open_until == now + timedelta(seconds=60)
    selected = await health.select([first, same_endpoint, other], now=now)
    assert selected and selected.index == next_index


async def test_late_failure_uses_the_latest_failure_as_the_window_end(health: RouteHealth) -> None:
    first = route()
    latest = START + timedelta(hours=1)
    failure = Failure(LLMErrorKind.SERVER)
    for second in (3, 2, 1, 0):
        await health.record(first, failure, now=latest - timedelta(seconds=second))
    before = await health.snapshot([first])
    boundary = latest - timedelta(minutes=5)
    late = Failure(LLMErrorKind.TIMEOUT)
    assert not await health.record(first, late, now=boundary)
    assert await health.snapshot([first]) == before

    assert await health.record(first, late, now=boundary + timedelta(microseconds=1))
    [status], token = await health.snapshot([first])
    assert token != before[1]
    assert status.live_state == "open" and status.last_error_kind == "server"
    assert status.open_until == latest + timedelta(seconds=60)


@pytest.mark.parametrize(("second", "needed"), [(299, 1), (300, 4), (3600, 5)])
async def test_legacy_count_preserves_known_recent_failures(
    db: AsyncSession, health: RouteHealth, second: int, needed: int
) -> None:
    first = route()
    endpoint, _ = scopes(first)
    db.add(
        LlmRouteHealth(
            scope_kind=endpoint.kind,
            scope_key=endpoint.key,
            failures=4,
            window_started_at=START,
            updated_at=START + timedelta(seconds=297),
            last_error_kind="server",
        )
    )
    await db.commit()
    now = START + timedelta(seconds=second)
    failure = Failure(LLMErrorKind.SERVER)
    for _ in range(needed - 1):
        assert not await health.record(first, failure, now=now)
    assert await health.record(first, failure, now=now)


@pytest.mark.parametrize("manual", [False, True], ids=["probe", "reset"])
async def test_recovered_route_starts_with_an_empty_window(
    health: RouteHealth, manual: bool
) -> None:
    first = route()
    failure = Failure(LLMErrorKind.CONNECT)
    now = datetime.now(UTC)
    for _ in range(5):
        await health.record(first, failure, now=now)
    now += timedelta(seconds=60)
    if manual:
        _, token = await health.snapshot([first])
        async with health.resetting([first], f'"{token}"'):
            pass
    else:
        probe = await health.select([first], now=now)
        assert probe and probe.once
        await health.record(first, None, probe=probe, now=now)
    for _ in range(4):
        assert not await health.record(first, failure, now=now)
    assert await health.record(first, failure, now=now)


async def test_off_preserves_a_partial_window_across_a_long_gap(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = route()
    failure = Failure(LLMErrorKind.RATE_LIMIT, status=429)
    now = START + timedelta(days=1)
    for stamp in (START, now):
        for _ in range(4):
            assert not await health.record(first, failure, now=stamp)
    before = await health.snapshot([first])
    monkeypatch.setattr(settings, "llm_route_health_enabled", False)
    assert not await health.record(first, failure, now=now)
    assert await health.snapshot([first]) == before
    monkeypatch.setattr(settings, "llm_route_health_enabled", True)
    assert await health.record(first, failure, now=now)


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


@pytest.mark.parametrize("streaming", [False, True])
async def test_all_routes_excluded_only_the_first_can_answer_or_fail(
    health: RouteHealth, monkeypatch: pytest.MonkeyPatch, streaming: bool
) -> None:
    from dataclasses import replace

    import openai
    from langchain_core.language_models import BaseChatModel

    from app.llm_gateway.middleware import invoke_with_fallback
    from tests.llm_gateway import fakes

    first = fakes.route(credential_id=uuid4())
    second = replace(
        first,
        base_url="https://openai.other.example.test/v1",
        credential_id=uuid4(),
        api_key="second",
    )
    backup = fakes.route("anthropic", credential_id=uuid4())
    routes = [first, second, backup]
    for item, failure in (
        (first, Failure(LLMErrorKind.AUTH, status=401)),
        (second, Failure(LLMErrorKind.SERVER, status=503)),
        (backup, Failure(LLMErrorKind.RATE_LIMIT, status=429)),
    ):
        for _ in range(5):
            await health.record(item, failure)
    before = await health.statuses(routes)
    assert [s.live_state for s in before] == ["open", "open", "open"]
    assert [s.last_error_kind for s in before] == ["auth", "server", "rate_limit"]
    reply = [fakes.frame("복구됨")] if streaming else "복구됨"
    wire = fakes.Provider(503, reply).install(monkeypatch)
    main, *others = [fakes.model(item.provider, route_=item, health=health) for item in routes]

    async def send(candidate: BaseChatModel) -> str:
        if streaming:
            return "".join([part.text async for part in candidate.astream("상태 확인")])
        return (await candidate.ainvoke("상태 확인")).text

    with pytest.raises(openai.InternalServerError, match="busy"):
        await invoke_with_fallback(main, others, send)
    assert wire.hosts == ["openai.example.test"]
    assert await health.statuses(routes) == before
    assert await invoke_with_fallback(main, others, send) == "복구됨"
    assert wire.hosts == ["openai.example.test", "openai.example.test"]
    recovered, *remaining = await health.statuses(routes)
    assert recovered.live_state == "closed" and recovered.last_error_kind is None
    assert remaining == before[1:]


async def test_platform_key_limit_is_shared_within_one_provider_only(health: RouteHealth) -> None:
    primary = Route("openai", "first", "")
    sibling = Route("openai", "second", "", base_url="https://example.test/v1")
    personal = route("first")
    unrelated = Route("anthropic", "first", "")
    await open_route(health, primary, LLMErrorKind.RATE_LIMIT)
    candidates = [primary, sibling, personal, unrelated]
    assert [s.live_state for s in await health.statuses(candidates)] == [
        "open",
        "open",
        "closed",
        "closed",
    ]
    selected = await health.select(candidates, now=START)
    assert selected and selected.index == 2 and not selected.once
    probe = await health.select(candidates, now=START + timedelta(minutes=1))
    assert probe and probe.index == 0 and probe.once
    await health.record(primary, None, probe=probe, now=START + timedelta(minutes=1))
    assert all(s.live_state == "closed" for s in await health.statuses(candidates))


async def test_per_user_chat_keeps_the_other_callers_connection_healthy(
    db: AsyncSession, health: RouteHealth, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import UUID

    import openai
    from langchain_core.language_models import BaseChatModel

    from app.agent_runtime.credential_access import AgentCredentialAccess
    from app.agent_runtime.credential_resolution import (
        resolve_llm_api_key_for_agent,
        resolved_llm_credential_id,
    )
    from app.agent_runtime.identity import (
        AGENT_IDENTITY_PER_USER,
        AgentRunSource,
        resolve_agent_run_identity,
    )
    from app.credentials.creation import CredentialCreation
    from app.llm_gateway.contracts import CallSpec
    from app.llm_gateway.credentials import model_route
    from app.llm_gateway.registry import resolve_chat_key
    from app.models.agent import Agent
    from app.models.model import Model
    from tests.authz.d04_support import OTHER_USER_ID, seed_scope
    from tests.authz.unit_scope_fixture import create_test_credential, unit_context
    from tests.conftest import TEST_USER_ID
    from tests.llm_gateway import fakes

    await seed_scope(db)
    owner = unit_context(TEST_USER_ID)
    model = Model(
        provider="openai_compatible",
        model_name=fakes.MODELS["openai"],
        display_name="Shared model",
        base_url=fakes.URLS["openai"],
    )
    agent = Agent(
        tenant_id=owner.tenant_id,
        org_id=owner.org_id,
        user_id=owner.user_id,
        name="Shared agent",
        model=model,
        system_prompt="",
        identity_mode=AGENT_IDENTITY_PER_USER,
    )
    db.add(agent)
    keys = {TEST_USER_ID: "fixture-owner", OTHER_USER_ID: "fixture-caller"}
    credentials = {}
    for user_id, value in keys.items():
        creation = CredentialCreation(
            definition_key=model.provider,
            name="My connection",
            data={"api_key": value, "base_url": model.base_url},
        )
        credentials[user_id] = await create_test_credential(db, creation, unit_context(user_id))
    await db.commit()
    await db.refresh(agent, attribute_names=["model", "llm_credential"])

    async def connect(user_id: UUID) -> tuple[Route, BaseChatModel]:
        context = unit_context(user_id)
        identity = resolve_agent_run_identity(
            agent_id=agent.id,
            agent_owner_user_id=agent.user_id,
            runtime_name=agent.runtime_name,
            identity_mode=agent.identity_mode,
            source=AgentRunSource.CHAT,
            caller_user_id=user_id,
        )
        access = AgentCredentialAccess(context, identity)
        key, _ = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
        chosen = resolved_llm_credential_id()
        assert key and chosen and UUID(chosen) == credentials[user_id].id
        target = model_route(model, key, credential_id=UUID(chosen))
        spec = CallSpec("chat", context.tenant_id, context.org_id, user_id, agent.id)
        return target, fakes.model(spec=spec, route_=target, health=health)

    wire = fakes.Provider("첫 사용자 정상", "두 번째 사용자 정상").install(monkeypatch)
    first, owner_chat = await connect(TEST_USER_ID)
    other, caller_chat = await connect(OTHER_USER_ID)
    assert first.credential_id != other.credential_id
    assert (await owner_chat.ainvoke("연결 확인")).text == "첫 사용자 정상"
    assert wire.sent[-1][2]["authorization"] == "Bearer " + keys[TEST_USER_ID]
    assert (await caller_chat.ainvoke("연결 확인")).text == "두 번째 사용자 정상"
    assert wire.sent[-1][2]["authorization"] == "Bearer " + keys[OTHER_USER_ID]

    wire.script = [401]
    for _ in range(5):
        with pytest.raises(openai.AuthenticationError):
            await owner_chat.ainvoke("연결 확인")
    unavailable, usable = await health.statuses([first, other])
    assert unavailable.live_state == "open" and unavailable.last_error_kind == "auth"
    assert usable.live_state == "closed" and usable.last_error_kind is None
    selection = await health.select([other])
    assert selection and not selection.once

    wire.script = ["계속 사용 가능", "복구됨"]
    assert (await caller_chat.ainvoke("다음 질문")).text == "계속 사용 가능"
    assert wire.sent[-1][2]["authorization"] == "Bearer " + keys[OTHER_USER_ID]
    assert (await health.statuses([first]))[0] == unavailable
    assert (await owner_chat.ainvoke("복구 확인")).text == "복구됨"
    assert wire.sent[-1][2]["authorization"] == "Bearer " + keys[TEST_USER_ID]
    assert all(item.live_state == "closed" for item in await health.statuses([first, other]))
