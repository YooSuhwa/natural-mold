from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.authz.moldy_private import invalidate_private_tabs, purge_closed_tabs
from app.authz.runtime import legacy_service
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.login_session import LoginSession
from app.models.moldy import MoldyPrivateSession, PrivateTextSlot
from app.schemas.moldy_private import PrivateMessage
from app.services import moldy_private as private
from app.tenancy.limit_capacity import active_run_count
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_sessions import configured as configured


@pytest.fixture
async def login(db, configured):
    login = LoginSession(user_id=TEST_USER_ID, expires_at=datetime.now(UTC) + timedelta(days=7))
    db.add(login)
    await db.commit()
    return login.id


async def test_tab_resume_requires_release_and_consumes_single_use_reference(db, configured, login):
    ctx = unit_context(TEST_USER_ID)
    opened = await private.start(db, ctx, login, configured, legacy_service())
    lease = SecretStr(opened.lease)
    row = await private.tab(db, ctx, login, opened.session_id, lease)
    assert row.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC) + timedelta(hours=24)
    state = private.text_for(row)
    state.messages.append(PrivateMessage(role="user", text="fixture-private-marker"))
    private.seal(row, state)
    await db.commit()
    assert row.encrypted and "fixture-private-marker" not in row.encrypted
    assert opened.lease not in str(row.lease_digest)
    resume = SecretStr(token_urlsafe(32))
    with pytest.raises(AppError):
        await private.tab(db, ctx, login, row.id, resume, resume=True)
    await private.release(db, row, resume)
    with pytest.raises(AppError):
        await private.tab(db, ctx, login, row.id, lease)
    resumed = await private.assign(
        db, await private.tab(db, ctx, login, row.id, resume, resume=True)
    )
    assert resumed.lease != opened.lease and resumed.messages == state.messages
    with pytest.raises(AppError):
        await private.tab(db, ctx, login, row.id, resume, resume=True)
    with pytest.raises(AppError):
        await private.tab(db, ctx, uuid4(), row.id, SecretStr(resumed.lease))
    assert not await db.scalar(select(Conversation.id))


@pytest.mark.parametrize("reason", ["logout", "org", "expiry"])
async def test_invalidation_precedes_physical_purge(db, configured, login, reason):
    ctx = unit_context(TEST_USER_ID)
    opened = await private.start(db, ctx, login, configured, legacy_service())
    now = datetime.now(UTC)
    if reason == "logout":
        (await db.get_one(LoginSession, login)).revoked_at = now
    elif reason == "org":
        await invalidate_private_tabs(db, TEST_USER_ID, login)
    else:
        (await db.get_one(MoldyPrivateSession, opened.session_id)).expires_at = now
    await db.commit()
    with pytest.raises(AppError) as error:
        await private.tab(db, ctx, login, opened.session_id, SecretStr(opened.lease))
    assert error.value.status == 404
    assert await db.scalar(select(MoldyPrivateSession.id)) == opened.session_id
    assert await purge_closed_tabs(db, now + timedelta(minutes=15)) == 1
    assert not await db.scalar(select(MoldyPrivateSession.id))


async def test_temporary_requests_use_company_capacity_until_completion_or_timeout(db, login):
    ctx = unit_context(TEST_USER_ID)
    now = datetime.now(UTC)
    for delta in [-5, 5]:
        db.add(
            PrivateTextSlot(
                id=uuid4(), tenant_id=ctx.tenant_id, expires_at=now + timedelta(minutes=delta)
            )
        )
    await db.commit()
    assert await active_run_count(db, ctx.tenant_id) == 1
    await purge_closed_tabs(db, now + timedelta(minutes=15))
    assert await active_run_count(db, ctx.tenant_id) == 0


@pytest.mark.parametrize("outcome", ["success", "blocked", "unavailable", "logout"])
async def test_private_model_has_no_chat_store_or_diagnostics(
    db, login, configured, monkeypatch, outcome, caplog
):
    from langchain_core.messages import AIMessage

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.models.conversation_run import ConversationRun
    from app.models.moldy import MoldyProfile, MoldyWork
    from app.observability.conversation_privacy import private_chat_diagnostics
    from app.schemas.moldy_private import PrivateTurn
    from app.services import moldy_private_turn as runner

    monkeypatch.setitem(runner.PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    calls = []

    class PrivateReply:
        def model_copy(self, *, update):
            assert update["cache"] is False
            return self

        async def ainvoke(self, messages, config):
            assert private_chat_diagnostics()
            calls.append(messages)
            if outcome == "unavailable":
                raise RuntimeError("marker-private-output")
            if outcome == "logout":
                await invalidate_private_tabs(db, TEST_USER_ID, login)
                await db.commit()
            return AIMessage(
                content="marker-private-output",
                usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )

    monkeypatch.setattr(
        "app.llm_gateway.credentials.scripted_chat", lambda *args, **kwargs: PrivateReply()
    )

    async def inspect(policy, text, *, direction="ingress"):
        if outcome == "blocked" and direction == "ingress":
            raise GateRejected(GateReason.POLICY_BLOCKED)
        return text.replace("marker", "safe")

    monkeypatch.setattr(runner, "inspect_text", inspect)
    ctx = unit_context(TEST_USER_ID)
    authz = legacy_service()
    opened = await private.start(db, ctx, login, configured, authz)
    data = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr("marker-private-input"))

    async def send():
        return await runner.send(
            db, ctx, authz, login, opened.session_id, SecretStr(opened.lease), data
        )

    if outcome == "success":
        response = await send()
        assert [msg.text for msg in response.messages] == [
            "safe-private-input",
            "safe-private-output",
        ]
        assert await send() == response
        assert len(calls[0]) == 2 and calls[0][-1].content == "safe-private-input"
    else:
        with pytest.raises(AppError):
            await send()
    if outcome == "unavailable":
        with pytest.raises(AppError):
            await send()
    assert len(calls) == (0 if outcome == "blocked" else 1)
    assert not private_chat_diagnostics()
    assert not await db.scalar(select(Conversation.id))
    assert not await db.scalar(select(ConversationRun.id))
    assert not await db.scalar(select(MoldyWork.id))
    assert not await db.scalar(select(MoldyProfile.main_conversation_id))
    assert not await db.scalar(select(PrivateTextSlot.id))
    assert "marker-private" not in caplog.text
    assert "marker-private" not in str(await db.scalar(select(MoldyPrivateSession.encrypted)))


async def test_private_http_scope_and_no_store(db, client, test_app, configured, login):
    from dataclasses import replace

    from app.dependencies import get_current_user
    from tests.conftest import override_get_current_user

    async def signed_in():
        return replace(await override_get_current_user(), login_session_id=login)

    test_app.dependency_overrides[get_current_user] = signed_in
    url = "/api/moldy/private/sessions"
    new = await client.post(url, json={"model_id": str(configured)})
    assert new.status_code == 200, new.text
    assert "no-store" in new.headers["cache-control"]
    url += "/" + new.json()["session_id"]

    def tab_headers(lease):
        return {"X-Moldy-Private-Tab": lease}

    first = tab_headers(new.json()["lease"])
    fresh = tab_headers(token_urlsafe(32))
    bad = await client.post(
        url + "/runs", headers=first, json={"marker-private-unknown": "marker-private-value"}
    )
    assert bad.status_code == 422 and "marker-private" not in bad.text
    assert "no-store" in bad.headers["cache-control"]
    assert (await client.get(url + "/snapshot", headers=fresh)).status_code == 404
    ref = token_urlsafe(32)
    assert (
        await client.post(url + "/release", headers=first, json={"resume": ref})
    ).status_code == 200
    assert (await client.get(url + "/snapshot", headers=first)).status_code == 404
    second = await client.post(url + "/resume", headers=tab_headers(ref))
    assert second.status_code == 200
    headers = tab_headers(second.json()["lease"])
    assert (await client.post(url + "/resume", headers=tab_headers(ref))).status_code == 404
    saved = await client.get(url + "/snapshot", headers=headers)
    assert saved.json()["messages"] == [] and "lease" not in saved.json()
    assert (await client.delete(url, headers=headers)).status_code == 200
    assert (await client.get(url + "/snapshot", headers=headers)).status_code == 404
    assert not await db.scalar(select(MoldyPrivateSession.id))


async def test_private_scripted_turn_and_revocation(
    db, client, test_app, configured, login, monkeypatch
):
    from dataclasses import replace

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.agent_runtime.model_provider_registry import PROVIDER_MAP
    from app.dependencies import get_current_user
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.organization import Organization
    from tests.authz.unit_scope_fixture import TEST_ORG_ID
    from tests.conftest import override_get_current_user

    monkeypatch.setitem(PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)

    async def signed_in():
        return replace(await override_get_current_user(), login_session_id=login)

    test_app.dependency_overrides[get_current_user] = signed_in
    base = "/api/moldy/private/sessions"
    opened = await client.post(base, json={"model_id": str(configured)})
    assert opened.status_code == 200
    uid = opened.json()["session_id"]
    headers = {"X-Moldy-Private-Tab": opened.json()["lease"]}
    body = {"text": "이 대화에서만 답해 주세요.", "request_id": str(uuid4()), "revision": 0}
    first = await client.post(f"{base}/{uid}/runs", headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert len(first.json()["messages"]) == 2
    assert first.json()["messages"][0]["text"] == body["text"]
    replay = await client.post(f"{base}/{uid}/runs", headers=headers, json=body)
    assert replay.json() == first.json()
    stale = await client.post(
        f"{base}/{uid}/runs", headers=headers, json={**body, "text": "다른 요청"}
    )
    assert stale.status_code == 409
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()
    assert (await client.get(f"{base}/{uid}/snapshot", headers=headers)).status_code == 404
    assert (await client.post(f"{base}/{uid}/runs", headers=headers, json=body)).status_code == 404
    assert (await client.delete(f"{base}/{uid}", headers=headers)).status_code == 200
    assert not await db.scalar(select(Conversation.id))


@pytest.mark.parametrize(
    "key",
    [
        "user_id",
        "org_id",
        "tenant_id",
        "login_id",
        "login_epoch",
        "model_id",
        "policy_version",
        "id",
    ],
)
async def test_private_ciphertext_is_bound_to_the_authorized_session(db, login, configured, key):
    ctx = unit_context(TEST_USER_ID)
    opened = await private.start(db, ctx, login, configured, legacy_service())
    row = await private.tab(db, ctx, login, opened.session_id, SecretStr(opened.lease))
    payload = private.text_for(row)
    payload.messages.append(PrivateMessage(role="user", text="original-private-message"))
    private.seal(row, payload)
    original = row.encrypted
    setattr(
        row,
        key,
        12 if key == "login_epoch" else "different" if key == "policy_version" else uuid4(),
    )
    with pytest.raises(AppError) as refusal:
        private.snapshot(row)
    assert "original-private-message" not in str(refusal.value)
    with pytest.raises(AppError):
        private.seal(row, payload)
    assert row.encrypted == original
    await db.rollback()


async def test_private_gateway_only_retains_usage_and_charges_once(
    db, configured, login, monkeypatch
):
    from decimal import Decimal
    from unittest.mock import AsyncMock

    from app.models.daily_spend_user import DailySpendUser
    from app.models.execution_contract import Attempt, ExecutionRequest, Reservation
    from app.models.model import Model
    from app.models.spend_event import SpendEvent
    from app.models.token_usage import TokenUsage
    from app.schemas.moldy_private import PrivateTurn
    from app.services import moldy_private_turn as runner
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import MODELS, URLS, Provider

    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(runner, "resolve_llm_api_key_for_agent", AsyncMock(return_value="fixture"))
    wire = Provider("비공개 답변").install(monkeypatch)
    model = await db.get_one(Model, configured)
    model.model_name = MODELS["openai"]
    model.provider = "openai"
    model.base_url = URLS["openai"]
    model.cost_per_input_token = Decimal("0.003")
    model.cost_per_output_token = Decimal("0.01")
    await db.commit()
    ctx = unit_context(TEST_USER_ID)
    authz = legacy_service()
    opened = await private.start(db, ctx, login, configured, authz)
    data = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr("비공개 입력"))
    args = (db, ctx, authz, login, opened.session_id, SecretStr(opened.lease), data)
    response = await runner.send(*args)
    assert response.messages[-1].text == "비공개 답변"
    assert await runner.send(*args) == response
    assert len(wire.sent) == 1
    [event] = (await db.scalars(select(SpendEvent))).all()
    [attempt] = (await db.scalars(select(Attempt))).all()
    [request] = (await db.scalars(select(ExecutionRequest))).all()
    assert event.purpose == attempt.purpose == "private_chat"
    assert (event.tokens_in, event.tokens_out, event.cost_usd) == (10, 4, Decimal("0.07"))
    assert event.user_id == ctx.user_id
    assert (await db.scalars(select(DailySpendUser))).one().request_count == 1
    assert (await db.scalars(select(Reservation))).one().state == "settled"
    assert request.conversation_id is None and request.origin_run_id is None
    assert await db.scalar(select(Conversation.id)) is None
    assert await db.scalar(select(TokenUsage.id)) is None
    assert await db.scalar(select(PrivateTextSlot.id)) is None


async def test_private_turn_metering_survives_an_old_caller_setting_and_replayed_input(
    db, configured, login, monkeypatch
):
    from decimal import Decimal
    from unittest.mock import AsyncMock

    import httpx2

    from app.config import settings
    from app.models.daily_spend_user import DailySpendUser
    from app.models.execution_contract import Attempt, Reservation
    from app.models.model import Model
    from app.schemas.moldy_private import PrivateTurn
    from app.services import moldy_private_turn as runner
    from tests.authz.lease_provider_wire import one_wire_for_both_paths
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import ANSWERS, MODELS, URLS

    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(runner, "resolve_llm_api_key_for_agent", AsyncMock(return_value="fixture"))
    model = await db.get_one(Model, configured)
    model.provider = "openai"
    model.model_name = MODELS["openai"]
    model.base_url = URLS["openai"]
    model.cost_per_input_token = Decimal("0.003")
    model.cost_per_output_token = Decimal("0.01")
    await db.commit()
    ctx, authz = unit_context(TEST_USER_ID), legacy_service()
    opened = await private.start(db, ctx, login, configured, authz)
    args = (db, ctx, authz, login, opened.session_id, SecretStr(opened.lease))
    first = PrivateTurn(request_id=uuid4(), revision=0, text=SecretStr("첫 입력"))
    second = PrivateTurn(request_id=uuid4(), revision=1, text=SecretStr("다음 입력"))
    answers = iter(["기존 응답", "새 응답"])

    def reply(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "openai.example.test"
        return httpx2.Response(200, json=ANSWERS["openai"](next(answers)))

    with one_wire_for_both_paths(monkeypatch, reply):
        with monkeypatch.context() as disabled:
            disabled.setenv("LLM_GATEWAY_CALLERS", "followup")
            assert not hasattr(settings, "llm_gateway_callers")
            original = await runner.send(*args, first)
            assert original.messages[-1].text == "기존 응답"
            [initial] = (await db.scalars(select(Attempt))).all()
            assert initial.purpose == "private_chat"
        assert await runner.send(*args, first) == original
        assert (await db.scalars(select(Attempt))).one().attempt_id == initial.attempt_id
        restored = await runner.send(*args, second)
        assert restored.messages[-1].text == "새 응답"
    attempts = (await db.scalars(select(Attempt))).all()
    holds = (await db.scalars(select(Reservation))).all()
    [daily] = (await db.scalars(select(DailySpendUser))).all()
    assert [a.purpose for a in attempts] == ["private_chat"] * 2
    assert {r.effect_id for r in holds} == {a.effect_id for a in attempts}
    assert [r.state for r in holds] == ["settled"] * 2
    assert (daily.request_count, daily.total_cost_usd) == (2, Decimal("0.14"))
    assert await db.scalar(select(Conversation.id)) is None
    assert await db.scalar(select(PrivateTextSlot.id)) is None
