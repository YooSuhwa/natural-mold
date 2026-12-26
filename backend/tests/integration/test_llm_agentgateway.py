"""One send through agentgateway, the authorization server and row security, end to end.

Set ``AGENTGATEWAY_BIN`` to an agentgateway v1.8.1 executable. CI takes it from the image.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.org_context import OrgContext
from app.config import settings
from app.credentials import tenant_encryption
from app.llm_authz.contract import GATEWAY, KEY, MODEL, PATH, REASON
from app.llm_authz.tokens import issue_token
from app.llm_gateway import transports
from app.llm_gateway.contracts import CallSpec, LogicalCall, Route, RouteCall, Ticket
from app.llm_gateway.errors import classify
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import PostgresLedger
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.emergency_stop import EmergencyStop
from app.models.execution_contract import Attempt
from app.models.model import Model
from app.models.organization import Tenant
from app.observability.otlp import trace_id_of
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.test_execution_contract import seed_chat
from tests.llm_gateway.fakes import no_wait
from tests.llm_gateway.live import BINARY, Stack, access_trace, live_stack
from tests.observability.receiver import receiving

pytestmark = pytest.mark.skipif(not BINARY, reason="AGENTGATEWAY_BIN is not set")
MODELS = {
    "openai": ("gpt-4o-mini", "openai", "authorization", "Bearer "),
    "anthropic": ("claude-sonnet-4-6", "anthropic", "x-api-key", ""),
    "google": ("gemini-3.1-flash-lite", "google_genai", "x-goog-api-key", ""),
}


@dataclass(frozen=True)
class Company:
    owner: async_sessionmaker[AsyncSession]
    app: async_sessionmaker[AsyncSession]
    spec: CallSpec
    routes: dict[str, Route]
    keys: dict[str, str]
    app_url: str

    async def change(self, table: Any, row_id: UUID | None, **values: Any) -> None:
        async with self.owner() as db:
            await db.execute(update(table).where(table.id == row_id).values(**values))
            await db.commit()

    async def attempts(self) -> list[Attempt]:
        async with self.owner() as db:
            query = select(Attempt).where(Attempt.tenant_id == self.spec.tenant_id)
            return list(await db.scalars(query.order_by(Attempt.started_at, Attempt.attempt_no)))

    def guard(self, provider: str = "openai", **changes: Any) -> GatewayGuard:
        return GatewayGuard.of(
            changes.pop("spec", self.spec),
            replace(self.routes[provider], **changes),
            PostgresLedger(self.app),
            sleep=no_wait,
        )

    def model(self, provider: str = "openai", params: Any = None, **changes: Any) -> Any:
        return transports.chat_model(self.guard(provider, **changes), **(params or {})).model


@pytest.fixture(scope="module")
def lab():
    with rls_lab() as ready:
        yield ready


@asynccontextmanager
async def seeded(lab: RlsLab) -> AsyncIterator[Company]:
    owner = create_async_engine(async_url(lab.admin_url))
    app = create_async_engine(async_url(lab.app_url))
    ctx = OrgContext(tenant_id=uuid4(), org_id=uuid4(), user_id=uuid4())
    run_id, routes, keys = uuid4(), {}, {}
    try:
        async with AsyncSession(owner, expire_on_commit=False) as db:
            conversation, agent = await seed_chat(db, ctx)
            for provider, (name, definition, *_) in MODELS.items():
                model = Model(
                    provider=provider,
                    model_name=name,
                    display_name=name,
                    tenant_id=ctx.tenant_id,
                    is_visible=True,
                )
                keys[provider] = f"real-{provider}-{uuid4().hex}"
                credential = Credential(
                    id=uuid4(),
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    scope="personal",
                    definition_key=definition,
                    name=provider,
                )
                await tenant_encryption.seal(credential, {"api_key": keys[provider]}, db=db)
                db.add_all([model, credential])
                await db.flush()
                routes[provider] = Route(
                    provider, name, "", model_id=model.id, credential_id=credential.id
                )
            db.add(
                ConversationRun(
                    id=run_id,
                    conversation_id=conversation,
                    agent_id=agent,
                    user_id=ctx.user_id,
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    source="chat",
                    status="running",
                )
            )
            assigned = {str(route.model_id): [str(ctx.org_id)] for route in routes.values()}
            await db.execute(
                text(
                    "UPDATE tenants SET settings = jsonb_set(settings::jsonb, "
                    "'{model_orgs}', cast(:orgs as jsonb))::json WHERE id = :id"
                ),
                {"id": ctx.tenant_id, "orgs": json.dumps(assigned)},
            )
            await db.commit()
        spec = CallSpec("chat", ctx.tenant_id, ctx.org_id, ctx.user_id, agent, run_id)
        yield Company(
            async_sessionmaker(owner, expire_on_commit=False),
            async_sessionmaker(app, expire_on_commit=False),
            spec,
            routes,
            keys,
            async_url(lab.app_url),
        )
    finally:
        await app.dispose()
        await owner.dispose()


@pytest.fixture
async def company(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Company]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "token-secret-" * 4)
    async with seeded(lab) as ready:
        yield ready


@pytest.fixture
async def stack(
    company: Company, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Stack]:
    environment = {
        "DATABASE_URL": company.app_url,
        "DB_RLS_ENABLED": "true",
        "ENCRYPTION_KEYS": settings.encryption_keys,
        "LLM_AUTHZ_TOKEN_SECRET": settings.llm_authz_token_secret,
    }
    async with live_stack(tmp_path, environment) as ready:
        monkeypatch.setattr(settings, "llm_agentgateway_url", ready.url)
        yield ready


async def recorded(company: Company, **changes: Any) -> tuple[RouteCall, str]:
    """A recorded send and its token, without the send."""
    spec = changes.pop("spec", company.spec)
    call = RouteCall(LogicalCall(), spec, company.guard(**changes).route, 5, 5, sends=1)
    call.route = replace(call.route, transport="agentgateway")
    ticket = await PostgresLedger(company.app).open(call)
    return call, await issue_token(call, ticket)


async def ask(stack: Stack, token: str, model: str = "gpt-4o-mini", **options: Any) -> Any:
    async with httpx.AsyncClient() as client:
        return await client.post(
            stack.url + options.pop("path", "/openai/v1/chat/completions"),
            headers={"authorization": f"Bearer {token}"},
            json={"model": model, "messages": [{"role": "user", "content": "재고"}]},
        )


def refused(response: Any) -> tuple[int, str | None]:
    return response.status_code, response.headers.get(REASON)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_the_provider_gets_the_key_and_the_worker_never_reads_it(
    provider: str, company: Company, stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.credential_resolution import usable_chat_key
    from app.credentials import service

    async def no_worker_key(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("the worker opened a provider key")

    monkeypatch.setattr(service, "decrypt_with_external", no_worker_key)
    route = company.routes[provider]
    assert route.credential_id and route.model_id
    async with company.owner() as db:
        credential = await db.get_one(Credential, route.credential_id)
        model = await db.get_one(Model, route.model_id)
        key = await usable_chat_key(credential, model)
    assert key == ""
    company.routes[provider] = replace(route, api_key=key)
    answer = await company.model(provider).ainvoke("창고 재고 알려줘")

    assert "37개" in answer.text
    [(_, headers)] = stack.provider.seen
    *_, name, prefix = MODELS[provider]
    assert headers[name] == prefix + company.keys[provider]
    assert not [header for header in headers if header.startswith("x-moldy")]
    [attempt] = await company.attempts()
    assert (attempt.outcome, attempt.transport) == ("success", "agentgateway")
    assert attempt.token_used_at is not None
    assert (attempt.tokens_in, attempt.tokens_out) == (10, 4)
    assert company.keys[provider] not in stack.log_text()


async def test_access_log_links_the_application_trace_only_for_traced_calls(
    company: Company, stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/openai/v1/chat/completions"
    sent: list[str | None] = []
    transmit = httpx.AsyncHTTPTransport.handle_async_request

    async def capture(
        transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url == httpx.URL(stack.url + path):
            sent.append(request.headers.get("traceparent"))
        return await transmit(transport, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    with (stack.logs / "agw.log").open() as log:
        for purpose in ("chat", "private_chat", "room_router"):
            spec = company.spec
            if purpose != "chat":
                spec = replace(spec, purpose=purpose, run_id=None, agent_id=None)
            with receiving(monkeypatch) as receiver:
                async with aclosing(transports.chat_model(company.guard(spec=spec))) as chat:
                    answer = await chat.model.ainvoke("재고")
                assert "37개" in answer.text
                header = sent.pop()
                logged = await access_trace(log, path)
                if purpose == "chat":
                    [attempt] = receiver.named("llm.attempt")
                    assert attempt.trace_id == trace_id_of(str(spec.run_id))
                    assert header == f"00-{attempt.trace_id}-{attempt.span_id}-01"
                    assert logged == attempt.trace_id
                else:
                    assert header is None
                    assert logged is None
                    assert not receiver.spans


async def test_the_responses_api_and_embeddings_pass(company: Company, stack: Stack) -> None:
    model = company.model(params={"use_responses_api": True})
    assert "37개" in (await model.ainvoke("재고")).text

    _, token = await recorded(company)
    async with httpx.AsyncClient() as client:
        answer = await client.post(
            stack.url + "/openai/v1/embeddings",
            headers={"authorization": f"Bearer {token}"},
            json={"model": "gpt-4o-mini", "input": "재고"},
        )
    assert answer.json()["data"][0]["embedding"] == [0.1, 0.2]
    assert [path for path, _ in stack.provider.seen] == ["/v1/responses", "/v1/embeddings"]


async def test_each_retry_uses_a_token_of_its_own(company: Company, stack: Stack) -> None:
    stack.provider.statuses = [503, 503]
    assert "37개" in (await company.model().ainvoke("재고")).text

    attempts = await company.attempts()
    assert [(a.error_kind, a.http_status) for a in attempts] == [
        ("server", 503),
        ("server", 503),
        (None, None),
    ]
    assert len({a.token_used_at for a in attempts}) == len(stack.provider.seen) == 3


async def test_a_token_opens_the_key_once(company: Company, stack: Stack) -> None:
    _, token = await recorded(company)
    answers = await asyncio.gather(*(ask(stack, token) for _ in range(8)))
    assert sorted(a.status_code for a in answers) == [200] + [403] * 7
    assert {refused(a) for a in answers if a.status_code == 403} == {(403, "token_used")}
    assert len(stack.provider.seen) == 1


async def test_a_token_is_only_for_its_model_and_path(company: Company, stack: Stack) -> None:
    _, token = await recorded(company)
    assert refused(await ask(stack, token, "gpt-5.4")) == (403, "route_mismatch")
    assert refused(await ask(stack, token, path="/openai/v1/files")) == (403, "route_mismatch")
    assert refused(await ask(stack, token + "x")) == (403, "token_invalid")
    assert not stack.provider.seen
    assert (await ask(stack, token)).status_code == 200


@pytest.mark.parametrize("how", ["cancelled", "finished", "closed"])
async def test_a_run_that_stopped_gets_no_key(how: str, company: Company, stack: Stack) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    values = {"cancelled": {"cancel_requested_at": now}, "finished": {"status": "completed"}}
    call, token = await recorded(company)
    if how == "closed":
        [attempt] = await company.attempts()
        async with company.owner() as db:
            await db.execute(
                update(Attempt)
                .where(Attempt.attempt_id == attempt.attempt_id)
                .values(ended_at=datetime.now(UTC), outcome="cancelled")
            )
            await db.commit()
        assert refused(await ask(stack, token)) == (403, "token_used")
    else:
        await company.change(ConversationRun, call.spec.run_id, **values[how])
        assert refused(await ask(stack, token)) == (403, "run_ended")
        with pytest.raises(Exception, match="refused") as caught:
            await company.model().ainvoke("재고")
        assert classify(caught.value).kind == "denied"
        assert (await company.attempts())[-1].error_kind == "denied"
    assert not stack.provider.seen


@pytest.mark.parametrize("scope", ["agent", "user"])
async def test_emergency_stop_between_issue_and_send(
    scope: str, company: Company, stack: Stack
) -> None:
    call, token = await recorded(company)
    stop = EmergencyStop(
        tenant_id=call.spec.tenant_id,
        scope_type=scope,
        scope_id=call.spec.agent_id if scope == "agent" else call.spec.user_id,
        reason="점검",
        stopped_at=datetime.now(UTC),
    )
    async with company.owner() as db:
        db.add(stop)
        await db.commit()

    assert refused(await ask(stack, token)) == (403, "run_ended")
    assert not stack.provider.seen
    assert (await company.attempts())[0].token_used_at is None

    await company.change(EmergencyStop, stop.id, status="released")
    assert (await ask(stack, token)).status_code == 200


@pytest.mark.parametrize("status", ["suspended", "deletion_scheduled"])
async def test_company_deactivated_between_issue_and_send(
    status: str, company: Company, stack: Stack
) -> None:
    _, token = await recorded(company)
    await company.change(Tenant, company.spec.tenant_id, status=status)

    assert refused(await ask(stack, token)) == (403, "company_inactive")
    assert not stack.provider.seen
    assert (await company.attempts())[0].token_used_at is None

    await company.change(Tenant, company.spec.tenant_id, status="active")
    assert (await ask(stack, token)).status_code == 200
    assert (await company.attempts())[0].token_used_at is not None


async def test_expiry_is_rechecked_between_binding_and_sending(
    company: Company, stack: Stack
) -> None:
    route = company.routes["openai"]
    _, token = await recorded(company)
    await company.change(
        Credential, route.credential_id, expires_on=datetime.now(UTC).date() - timedelta(days=1)
    )
    assert refused(await ask(stack, token)) == (403, "credential_unavailable")
    assert not stack.provider.seen
    await company.change(Credential, route.credential_id, expires_on=None)
    assert (await ask(stack, token)).status_code == 200


async def test_what_the_company_took_back_is_refused(company: Company, stack: Stack) -> None:
    route = company.routes["openai"]
    _, token = await recorded(company)
    await company.change(Credential, route.credential_id, status="revoked")
    assert refused(await ask(stack, token)) == (403, "credential_unavailable")
    await company.change(Credential, route.credential_id, status="active")
    await company.change(Credential, route.credential_id, allowed_hosts=["litellm.internal"])
    assert refused(await ask(stack, token)) == (403, "credential_unavailable")
    await company.change(Credential, route.credential_id, allowed_hosts=["api.openai.com"])
    await company.change(Model, route.model_id, is_visible=False)
    assert refused(await ask(stack, token)) == (403, "model_not_allowed")
    await company.change(Model, route.model_id, is_visible=True)
    assert (await ask(stack, token)).status_code == 200


async def test_another_companys_key_is_out_of_reach(
    company: Company, stack: Stack, lab: RlsLab
) -> None:
    async with seeded(lab) as other:
        foreign = other.routes["openai"].credential_id
        _, token = await recorded(company, credential_id=foreign)
        assert refused(await ask(stack, token)) == (403, "credential_unavailable")
        stranger = replace(company.spec, tenant_id=other.spec.tenant_id)
        call, _ = await recorded(company)
        [*_, attempt] = await company.attempts()
        call.spec = stranger
        forged = await issue_token(call, Ticket(attempt.attempt_id, Decimal(0)))
        assert refused(await ask(stack, forged)) == (403, "token_used")
    assert not stack.provider.seen


async def test_a_providers_403_is_not_moldys(company: Company, stack: Stack) -> None:
    stack.provider.statuses = [403]
    with pytest.raises(Exception, match="from the provider") as caught:
        await company.model().ainvoke("재고")
    failure = classify(caught.value)
    assert (failure.kind, failure.status, failure.request_id) == ("auth", 403, "provider-1")


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_without_the_authorization_server_nothing_is_sent(
    provider: str, company: Company, stack: Stack
) -> None:
    stack.authz.kill()
    await stack.authz.wait()
    with pytest.raises(Exception, match="authorization failed") as caught:
        await company.model(provider).ainvoke("재고")
    assert classify(caught.value).kind == "gateway"
    attempts = await company.attempts()
    assert [(a.error_kind, a.http_status) for a in attempts] == [("gateway", 503)] * 3
    assert not stack.provider.seen


async def _cancel_after_first_output(
    company: Company,
    stack: Stack,
    *,
    input_price: Decimal | None = None,
    output_price: Decimal | None = None,
) -> Attempt:
    stack.provider.slow = True
    chunks = company.model(input_price=input_price, output_price=output_price).astream("재고")
    async for chunk in chunks:
        if chunk.text:
            break
    await chunks.aclose()
    async with asyncio.timeout(30):
        await stack.provider.cut.wait()
    [attempt] = await company.attempts()
    return attempt


async def test_a_cancelled_stream_stops_the_provider(company: Company, stack: Stack) -> None:
    attempt = await _cancel_after_first_output(
        company, stack, input_price=Decimal("0.003"), output_price=Decimal("0.01")
    )
    assert (attempt.outcome, attempt.cost_source) == ("cancelled", "estimate")


async def test_a_cancelled_stream_without_rates_keeps_the_cost_unknown(
    company: Company, stack: Stack
) -> None:
    attempt = await _cancel_after_first_output(company, stack)
    assert (attempt.outcome, attempt.cost_source) == ("cancelled", "unknown")


async def test_only_agentgateway_may_ask_for_a_key(company: Company, stack: Stack) -> None:
    _, token = await recorded(company)
    headers = {
        "authorization": f"Bearer {token}",
        PATH: "/openai/v1/chat/completions",
        MODEL: "gpt-4o-mini",
    }
    async with httpx.AsyncClient() as client:
        url = stack.authz_url + "/authorize/openai"
        stranger = await client.post(url, headers=headers)
        assert refused(stranger) == (403, "gateway_unknown") and KEY not in stranger.headers
        known = await client.post(url, headers=headers | {GATEWAY: stack.gateway_secret})
        assert known.headers[KEY] == company.keys["openai"]
    written = stack.log_text()
    assert token not in written and stack.gateway_secret not in written
    assert company.keys["openai"] not in written


async def test_a_designated_company_credential_works_with_platform_models_off(
    company: Company, stack: Stack
) -> None:
    route = company.routes["openai"]
    await company.change(
        Credential, route.credential_id, user_id=None, org_id=None, scope="tenant", is_system=True
    )
    orgs = [str(company.spec.org_id)]
    await company.change(
        Tenant,
        company.spec.tenant_id,
        limits={"allow_system_models": False},
        settings={
            "model_orgs": {str(route.model_id): orgs},
            "credential_orgs": {str(route.credential_id): orgs},
        },
    )
    answer = await company.model().ainvoke("창고 재고 알려줘")
    assert "37개" in answer.text
    assert (await company.attempts())[-1].outcome == "success"


@pytest.mark.parametrize(
    ("purpose", "status"),
    [("model_routing", "queued"), ("followup", "completed"), ("memory", "completed")],
)
async def test_auxiliary_send_links_the_original_run_without_using_it_for_authorization(
    company: Company, stack: Stack, purpose: str, status: str
):
    from app.llm_gateway.credentials import auxiliary_chat
    from app.models.execution_contract import ExecutionRequest, Reservation
    from app.models.spend_event import SpendEvent

    origin = company.spec.run_id
    await company.change(ConversationRun, origin, status=status)
    spec = replace(company.spec, purpose=purpose, run_id=None, origin_run_id=origin)
    route = replace(
        company.routes["openai"],
        input_price=Decimal("0.003"),
        output_price=Decimal("0.01"),
    )
    async with auxiliary_chat(
        spec, route, enabled=True, ledger=PostgresLedger(company.app)
    ) as chat:
        assert "37개" in (await chat.ainvoke("창고 재고 알려줘")).text
    [(_, headers)] = stack.provider.seen
    assert headers["authorization"] == "Bearer " + company.keys["openai"]
    [attempt] = await company.attempts()
    assert (attempt.purpose, attempt.run_id, attempt.outcome) == (purpose, None, "success")
    assert attempt.transport == "agentgateway" and attempt.token_used_at is not None
    async with company.owner() as db:
        request = await db.get_one(ExecutionRequest, attempt.request_id)
        assert (request.origin_run_id, request.conversation_id) == (origin, None)
        assert request.state == "succeeded"
        [reservation] = (
            await db.scalars(select(Reservation).where(Reservation.tenant_id == spec.tenant_id))
        ).all()
        assert reservation.state == "settled" and reservation.actual_amount == Decimal("0.07")
        [event] = (
            await db.scalars(select(SpendEvent).where(SpendEvent.tenant_id == spec.tenant_id))
        ).all()
        assert (event.purpose, event.cost_usd, event.user_id) == (
            purpose,
            Decimal("0.07"),
            spec.user_id,
        )
