from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_gateway import transports
from app.llm_gateway.guard import usage_of
from app.models.conversation_run import ConversationRun
from app.models.daily_spend_user import DailySpendUser
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.services import followup_service as service
from app.services.followup_usage import system_model_usage
from app.services.system_credential_resolver import ResolvedSystemModel
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.conftest import TEST_USER_ID, TestSession, override_get_current_user
from tests.test_followup_suggestion import _Msg, _seed_conversation

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def followup(db: AsyncSession, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", False)
    monkeypatch.setattr("app.database.async_session", TestSession)
    await ensure_unit_scope(db, await override_get_current_user())
    conversation = await _seed_conversation(db)
    run = ConversationRun(
        conversation_id=conversation.id,
        org_id=conversation.org_id,
        tenant_id=conversation.tenant_id,
        user_id=TEST_USER_ID,
        agent_id=conversation.agent_id,
        resource_owner_user_id=TEST_USER_ID,
        credential_subject_user_id=TEST_USER_ID,
        run_source="CHAT",
        invoker_type="user",
        source="chat",
        status="completed",
        metadata_json={"basic_tools_v2": True},
    )
    model = Model(
        provider="openai_compatible",
        model_name="suggest",
        display_name="suggest",
        base_url="https://gateway.test/v1",
        cost_per_input_token=Decimal("0.00001"),
        cost_per_output_token=Decimal("0.00002"),
    )
    db.add_all([run, model])
    await db.commit()
    resolved = ResolvedSystemModel(model.provider, model.model_name, "fixture", model.base_url)
    resolver = AsyncMock(return_value=resolved)
    monkeypatch.setattr(service, "resolve_system_model", resolver)
    monkeypatch.setattr(
        service.chat_service,
        "list_messages_from_checkpointer",
        AsyncMock(return_value=[_Msg("user", "요청"), _Msg("assistant", "답변")]),
    )
    invoke = AsyncMock(
        return_value=SimpleNamespace(
            content="정리해줘",
            usage_metadata={"input_tokens": 12, "output_tokens": 4},
            response_metadata={"token_usage": {"prompt_tokens": 12, "completion_tokens": 4}},
        )
    )
    real_transport = transports.chat_model
    guards = []

    def transport(guard, **params):
        guards.append(guard)

        async def call(messages):
            return await guard.send(lambda: invoke(messages), measure=usage_of, input_tokens=5)

        return SimpleNamespace(model=SimpleNamespace(ainvoke=call), aclose=AsyncMock())

    monkeypatch.setattr(transports, "chat_model", transport)

    async def send():
        return await service.generate_followup_suggestion(db, conversation, TEST_USER_ID)

    return SimpleNamespace(
        send=send,
        invoke=invoke,
        run=run,
        model=model,
        guards=guards,
        real_transport=real_transport,
        resolver=resolver,
    )


async def test_suggestion_is_billed_once_to_the_system_model(
    db: AsyncSession, followup, caplog: pytest.LogCaptureFixture
):
    from scripts.summarize_spend_attempts import summarize

    caplog.set_level("INFO", logger="app.services.followup_usage")
    case = followup
    assert await case.send() == "정리해줘"
    assert await case.send() is None
    case.invoke.assert_awaited_once()
    assert summarize(caplog.messages) == {"events": 1, "counts": {"started": 1, "measured": 1}}
    [guard] = case.guards
    assert guard.limits.per_route == guard.limits.total == 1
    assert case.resolver.call_args.kwargs["tenant_id"] == case.run.tenant_id
    assert await db.scalar(select(TokenUsage)) is None
    event = (await db.scalars(select(SpendEvent))).one()
    assert event.settled_at and event.purpose == "followup"
    assert (event.tokens_in, event.tokens_out, event.cost_usd) == (12, 4, Decimal("0.0002"))
    assert (event.model_id, event.agent_id, event.user_id) == (
        case.model.id,
        case.run.agent_id,
        TEST_USER_ID,
    )
    assert (event.tenant_id, event.org_id) == (case.run.tenant_id, case.run.org_id)
    daily = (await db.scalars(select(DailySpendUser))).one()
    assert (
        daily.total_tokens_in,
        daily.total_tokens_out,
        daily.request_count,
        daily.total_cost_usd,
    ) == (12, 4, 1, Decimal("0.0002"))
    await db.refresh(case.run)
    assert case.run.metadata_json["basic_tools_v2"] is True


async def test_a_suggestion_with_cached_input_is_billed_at_the_cache_price(
    db: AsyncSession, followup
):
    details = {"cache_read": 9_000, "cache_creation": 500}
    answer = SimpleNamespace(
        content="정리해줘",
        usage_metadata={
            "input_tokens": 10_000,
            "output_tokens": 0,
            "input_token_details": details,
        },
    )
    followup.invoke.return_value = answer
    followup.model.cost_per_cache_read_token = Decimal("0.000001")
    followup.model.cost_per_cache_write_token = Decimal("0.0000125")
    await db.commit()
    assert await followup.send() == "정리해줘"
    [event] = (await db.scalars(select(SpendEvent))).all()
    measured = system_model_usage(answer, followup.model)
    assert measured and measured["estimated_cost"] == float(event.cost_usd or 0) == 0.02025


async def test_empty_suggestion_still_costs_tokens(db: AsyncSession, followup):
    followup.invoke.return_value = SimpleNamespace(
        content="",
        usage_metadata={"input_tokens": 7, "output_tokens": 3},
        response_metadata={"token_usage": {"prompt_tokens": 7, "completion_tokens": 3}},
    )
    followup.model.cost_per_output_token = None
    await db.commit()
    assert await followup.send() is None
    [event] = (await db.scalars(select(SpendEvent))).all()
    assert (event.tokens_in, event.tokens_out, event.cost_source) == (7, 3, "unknown")
    assert await db.scalar(select(TokenUsage)) is None


async def test_timeout_is_not_retried(db: AsyncSession, followup):
    followup.invoke.side_effect = TimeoutError()
    assert await followup.send() is None
    assert await followup.send() is None
    followup.invoke.assert_awaited_once()
    assert await db.scalar(select(TokenUsage)) is None


async def test_incomplete_turn_is_not_sent(db: AsyncSession, followup):
    followup.run.status = "interrupted"
    await db.commit()
    assert await followup.send() is None
    followup.invoke.assert_not_awaited()


async def test_suggestion_respects_budget_before_dispatch(
    db: AsyncSession, followup, monkeypatch: pytest.MonkeyPatch
):
    from app.tenancy.limits import UsageLimits

    check = AsyncMock(side_effect=PermissionError())
    monkeypatch.setattr(UsageLimits, "check", check)
    assert await followup.send() is None
    check.assert_awaited_once()
    followup.invoke.assert_not_awaited()
    assert await db.scalar(select(SpendEvent)) is None


async def test_membership_revoked_during_call_withholds_suggestion_but_books_it(
    db: AsyncSession, followup
):
    from app.models.organization import OrganizationMember

    async def revoked(*args):
        member = await db.get(OrganizationMember, (followup.run.org_id, TEST_USER_ID))
        assert member is not None
        await db.delete(member)
        await db.commit()
        return followup.invoke.return_value

    followup.invoke.side_effect = revoked
    assert await followup.send() is None
    assert (await db.scalars(select(SpendEvent))).one().tokens_in == 12


async def test_missing_usage_is_visible_and_not_retried(db: AsyncSession, followup):
    followup.invoke.return_value = SimpleNamespace(content="제안")
    await followup.send()
    await db.refresh(followup.run)
    assert followup.run.metadata_json["followup_suggestion"] == "unmeasured"
    assert await followup.send() is None
    followup.invoke.assert_awaited_once()
    [event] = (await db.scalars(select(SpendEvent))).all()
    assert (event.tokens_in, event.tokens_out) == (5, 0)


@pytest.mark.parametrize(
    "header", ["NaN", "Infinity", "-1", "99999999999", "invalid", "1e333333333"]
)
async def test_gateway_rejects_invalid_costs(header: str):
    import httpx2

    from app.agent_runtime.gateway_cost import capture_gateway_cost, observe_gateway_cost

    with capture_gateway_cost() as receipt:
        await observe_gateway_cost(
            httpx2.Response(200, headers={"x-litellm-response-cost": header})
        )
        assert receipt.cost is None


async def test_header_fallback_is_isolated_and_never_billed_twice(db: AsyncSession, followup):
    import httpx2

    from app.agent_runtime.gateway_cost import capture_gateway_cost, observe_gateway_cost

    async def report(*args):
        await observe_gateway_cost(
            httpx2.Response(200, headers={"x-litellm-response-cost": "0.00018075"})
        )
        return followup.invoke.return_value

    followup.model.cost_per_input_token = followup.model.cost_per_output_token = Decimal(0)
    await db.commit()
    followup.invoke.side_effect = report
    with capture_gateway_cost() as outer:
        await followup.send()
        assert outer.cost is None
    assert (await db.scalars(select(SpendEvent))).one().cost_usd == Decimal("0.00018075")
    assert (await db.scalars(select(DailySpendUser))).one().total_cost_usd == Decimal("0.00018075")


async def test_cancellation_does_not_reopen_the_turn(db: AsyncSession, followup):
    import asyncio

    followup.invoke.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await followup.send()
    assert await followup.send() is None
    followup.invoke.assert_awaited_once()
    await db.refresh(followup.run)
    assert followup.run.metadata_json["followup_suggestion"] == "unmeasured"


async def test_identical_text_on_next_turn_is_a_new_call(db: AsyncSession, followup):
    assert await followup.send()
    run = followup.run
    db.add(
        ConversationRun(
            conversation_id=run.conversation_id,
            agent_id=run.agent_id,
            org_id=run.org_id,
            tenant_id=run.tenant_id,
            user_id=run.user_id,
            source="regenerate",
            run_source="CHAT",
            invoker_type="user",
            status="completed",
        )
    )
    await db.commit()
    assert await followup.send()
    assert len((await db.scalars(select(SpendEvent))).all()) == 2
    assert (await db.scalars(select(DailySpendUser))).one().request_count == 2


@pytest.mark.parametrize("header", [None, "0.00018075"])
async def test_gateway_settles_the_followup_once_and_keeps_its_origin(
    db: AsyncSession, followup, monkeypatch: pytest.MonkeyPatch, header: str | None
):
    from app.models.execution_contract import Attempt, ExecutionRequest, Reservation
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import URLS, Provider

    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(transports, "chat_model", followup.real_transport)
    provider = Provider("정리해줘", headers={"x-litellm-response-cost": header} if header else {})
    wire = provider.install(monkeypatch)
    followup.model.base_url = URLS["openai"]
    followup.resolver.return_value = ResolvedSystemModel(
        followup.model.provider, followup.model.model_name, "fixture", followup.model.base_url
    )
    if header:
        followup.model.cost_per_input_token = followup.model.cost_per_output_token = Decimal(0)
    await db.commit()
    assert await followup.send() == "정리해줘"
    assert await followup.send() is None
    assert len(wire.sent) == 1
    [event] = (await db.scalars(select(SpendEvent))).all()
    [request] = (await db.scalars(select(ExecutionRequest))).all()
    [attempt] = (await db.scalars(select(Attempt))).all()
    [reservation] = (await db.scalars(select(Reservation))).all()
    assert request.source_kind == "llm_call" and request.origin_run_id == followup.run.id
    assert request.conversation_id is None and request.state == "succeeded"
    assert event.cost_usd == Decimal(header or "0.00018")
    assert (event.tokens_in, event.tokens_out, event.user_id) == (10, 4, TEST_USER_ID)
    assert (event.org_id, event.tenant_id) == (followup.run.org_id, followup.run.tenant_id)
    assert event.model_id == followup.model.id and event.agent_id == followup.run.agent_id
    assert event.cost_source == ("provider" if header else "catalog")
    assert event.purpose == attempt.purpose == "followup"
    assert reservation.state == "settled" and reservation.actual_amount == event.cost_usd
    assert await db.scalar(select(TokenUsage)) is None
    [daily] = (await db.scalars(select(DailySpendUser))).all()
    assert daily.request_count == 1 and daily.total_cost_usd == event.cost_usd
    await db.refresh(followup.run)
    assert followup.run.metadata_json["followup_suggestion"] == "settled"


@pytest.fixture
async def gateway_followup(db: AsyncSession, monkeypatch: pytest.MonkeyPatch, followup):
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import URLS, Provider

    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(transports, "chat_model", followup.real_transport)
    followup.model.base_url = URLS["openai"]
    followup.resolver.return_value = ResolvedSystemModel(
        followup.model.provider, followup.model.model_name, "fixture", followup.model.base_url
    )
    await db.commit()
    followup.wire = Provider("표로 정리해줘").install(monkeypatch)
    return followup


@pytest.mark.parametrize("reason", ["interrupted", "budget"])
async def test_gateway_suggestion_waits_for_a_completed_authorized_turn(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, gateway_followup, reason: str
):
    from app.models.execution_contract import Attempt, Reservation
    from app.tenancy.limits import UsageLimits

    case = gateway_followup
    with monkeypatch.context() as stopped:
        if reason == "budget":
            stopped.setattr(UsageLimits, "check", AsyncMock(side_effect=PermissionError()))
        else:
            case.run.status = "interrupted"
            await db.commit()
        assert await case.send() is None
        assert not case.wire.sent
        assert await db.scalar(select(Attempt)) is None
        assert await db.scalar(select(Reservation)) is None
        assert await db.scalar(select(SpendEvent)) is None
    case.run.status = "completed"
    await db.commit()
    assert await case.send() == "표로 정리해줘"
    assert await case.send() is None
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert (charge.purpose, charge.cost_usd) == ("followup", Decimal("0.00018"))


async def test_gateway_revocation_hides_the_returned_suggestion_but_settles_usage(
    db: AsyncSession, gateway_followup, monkeypatch: pytest.MonkeyPatch
):
    import httpx2

    from app.agent_runtime import lease_owned_model_client
    from app.models.execution_contract import Attempt, Reservation
    from app.models.organization import OrganizationMember

    case = gateway_followup

    async def revoked(request: httpx2.Request) -> httpx2.Response:
        member = await db.get_one(OrganizationMember, (case.run.org_id, TEST_USER_ID))
        await db.delete(member)
        await db.commit()
        return case.wire.answer(httpx2)(request)

    monkeypatch.setattr(
        lease_owned_model_client, "_new_async_transport", lambda lib: lib.MockTransport(revoked)
    )
    assert await case.send() is None
    assert await case.send() is None
    [attempt] = (await db.scalars(select(Attempt))).all()
    [charge] = (await db.scalars(select(SpendEvent))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    assert attempt.outcome == "success" and hold.effect_id == attempt.effect_id
    assert (charge.user_id, charge.tokens_in, charge.tokens_out) == (TEST_USER_ID, 10, 4)
    assert charge.purpose == "followup" and hold.state == "settled"
    assert charge.cost_usd == hold.actual_amount == Decimal("0.00018")
    assert await db.scalar(select(TokenUsage)) is None


@pytest.mark.parametrize("reason", ["timeout", "cancelled", "server"])
async def test_gateway_incomplete_suggestion_does_not_reopen_or_charge_an_answer(
    db: AsyncSession, gateway_followup, reason: str, monkeypatch: pytest.MonkeyPatch
):
    import asyncio

    import httpx2

    from app.models.execution_contract import Attempt, Reservation

    case = gateway_followup
    case.wire.script = [
        {"timeout": httpx2.ReadTimeout, "cancelled": "도중 취소", "server": 503}[reason],
        "다시 보내면 안 되는 응답",
    ]
    if reason == "cancelled":
        from app.agent_runtime import lease_owned_model_client

        dispatched = asyncio.Event()

        async def pending(request: httpx2.Request) -> httpx2.Response:
            reply = case.wire.answer(httpx2)(request)
            dispatched.set()
            await asyncio.Event().wait()
            return reply

        monkeypatch.setattr(
            lease_owned_model_client, "_new_async_transport", lambda lib: lib.MockTransport(pending)
        )
        async with asyncio.timeout(30):
            task = asyncio.create_task(case.send())
            await dispatched.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    else:
        assert await case.send() is None
    assert await case.send() is None
    await db.refresh(case.run)
    assert case.run.metadata_json["followup_suggestion"] == "unmeasured"
    [attempt] = (await db.scalars(select(Attempt))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    assert attempt.error_kind == reason and attempt.purpose == "followup"
    assert case.wire.hosts == ["openai.example.test"]
    assert await db.scalar(select(TokenUsage)) is None
    if reason == "server":
        assert hold.state == "released"
        assert await db.scalar(select(SpendEvent)) is None
    else:
        [charge] = (await db.scalars(select(SpendEvent))).all()
        assert charge.event_id == attempt.attempt_id and charge.cost_source == "estimate"
        assert charge.tokens_out == 0
        assert charge.tokens_in is not None and charge.tokens_in > 0
        assert hold.state == "settled"
        assert charge.cost_usd == hold.actual_amount == charge.tokens_in * Decimal("0.00001")


async def test_gateway_empty_suggestion_is_still_booked_only_once(
    db: AsyncSession, gateway_followup
):
    case = gateway_followup
    case.wire.script = ["", "중복 제안"]
    assert await case.send() is None
    assert await case.send() is None
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert (charge.purpose, charge.tokens_in, charge.tokens_out) == ("followup", 10, 4)
    assert charge.cost_usd == Decimal("0.00018")
    assert await db.scalar(select(TokenUsage)) is None


async def test_the_old_caller_setting_cannot_duplicate_followup_billing_across_turns(
    db: AsyncSession, gateway_followup, monkeypatch: pytest.MonkeyPatch
):
    from app.models.execution_contract import Attempt, ExecutionRequest

    case = gateway_followup
    run = case.run
    case.wire.script = ["정리해줘", "표로 정리해줘"]
    with monkeypatch.context() as legacy:
        legacy.setenv("LLM_GATEWAY_CALLERS", "room_router")
        assert await case.send() == "정리해줘"
        [attempt] = (await db.scalars(select(Attempt))).all()
        first = await db.get_one(ExecutionRequest, attempt.request_id)
        assert first.origin_run_id == run.id
        assert attempt.purpose == "followup"
        assert await db.scalar(select(TokenUsage)) is None
    assert await case.send() is None
    assert (await db.scalars(select(Attempt))).one().attempt_id == attempt.attempt_id
    next_turn = ConversationRun(
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        org_id=run.org_id,
        tenant_id=run.tenant_id,
        user_id=run.user_id,
        source="regenerate",
        run_source="CHAT",
        invoker_type="user",
        status="completed",
    )
    db.add(next_turn)
    await db.commit()
    assert await case.send() == "표로 정리해줘"
    assert await case.send() is None
    requests = (await db.scalars(select(ExecutionRequest))).all()
    assert {request.origin_run_id for request in requests} == {run.id, next_turn.id}
    assert await db.scalar(select(TokenUsage)) is None
    assert list(await db.scalars(select(SpendEvent.cost_usd))) == [Decimal("0.00018")] * 2
    [daily] = (await db.scalars(select(DailySpendUser))).all()
    assert daily.request_count == 2 and daily.total_cost_usd == Decimal("0.00036")


async def test_gateway_missing_usage_is_visible_without_reopening_the_followup(
    db: AsyncSession, gateway_followup, monkeypatch: pytest.MonkeyPatch
):
    from app.models.execution_contract import Attempt, Reservation
    from tests.llm_gateway.fakes import ANSWERS

    original = ANSWERS["openai"]

    def no_usage(text: str):
        reply = original(text)
        del reply["usage"]
        return reply

    monkeypatch.setitem(ANSWERS, "openai", no_usage)
    case = gateway_followup
    assert await case.send() == "표로 정리해줘"
    assert await case.send() is None
    await db.refresh(case.run)
    assert case.run.metadata_json["followup_suggestion"] == "unmeasured"
    [attempt] = (await db.scalars(select(Attempt))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    assert attempt.outcome == "success" and hold.state == "settled"
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert charge.tokens_out == 0 and charge.cost_usd == hold.actual_amount
    assert await db.scalar(select(TokenUsage)) is None
