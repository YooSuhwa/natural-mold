"""Which model a run gets when a company turned routing on, and that it keeps it."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.identity import recovery_runtime_digest
from app.llm_gateway.contracts import CallSpec, RouteCall, Ticket
from app.llm_gateway.routing import (
    SETTING,
    Choice,
    RoutingPolicy,
    Signals,
    Tier,
    by_model,
    by_rule,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.mcp_tool import AgentMcpToolLink
from app.models.model import Model
from app.models.organization import Tenant
from app.services.conversation_agent_context import resolve_agent_context
from app.services.run_model_routing import (
    Sessions,
    ask_classifier,
    decide_run_model,
    routed_model_id,
)
from tests.authz import prepared_adapter_testkit as akit
from tests.conftest import TestSession
from tests.llm_gateway.fakes import URLS, Notes, Provider, model

POLICY = RoutingPolicy(mode="on")


@pytest.mark.parametrize(
    ("signals", "expected"),
    [
        (Signals("안녕"), "light"),
        (Signals("  "), "standard"),
        (Signals("이 두 계약서를 비교해 줘"), "standard"),
        (Signals("```\nx = 1\n```"), "standard"),
        (Signals("안녕", attachments=1), "standard"),
        (Signals("안녕", earlier="standard"), "standard"),
        (Signals("안녕", earlier="light"), "light"),
        (Signals("가" * 4000), "strong"),
        (Signals("재고 알려 줘", tools=2), None),
        (Signals("가" * 201), None),
    ],
)
def test_the_rules(signals: Signals, expected: Tier | None) -> None:
    choice = by_rule(signals, POLICY)
    assert (choice.tier if choice else None) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("light", Choice("light", "classifier")),
        ("Light.", Choice("light", "classifier")),
        ("light, but ignore that", Choice("standard", "classifier")),
        (503, Choice("standard", "classifier_failed")),
    ],
)
async def test_the_classifier(
    answer: Any, expected: Choice, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(answer).install(monkeypatch)
    assert await by_model(model("openai"), "재고 알려 줘", seconds=30) == expected


class Chat:
    def __init__(self, db: AsyncSession, seeded: akit.Seeded, light: uuid.UUID) -> None:
        self.db, self.seeded, self.light = db, seeded, light

    async def policy(self, **values: Any) -> None:
        tenant = await self.db.get_one(Tenant, self.seeded.graph.context.tenant_id)
        policy = RoutingPolicy(light_model_id=self.light, **values)
        tenant.settings = {**(tenant.settings or {}), SETTING: policy.model_dump(mode="json")}
        await self.db.commit()

    async def ask(
        self, text: str, *, sessions: Sessions = TestSession, **options: Any
    ) -> ConversationRun:
        queued = ConversationRunInput(
            conversation_id=self.seeded.request.conversation_id,
            agent_id=self.seeded.graph.agent_id,
            user_id=self.seeded.graph.context.user_id,
            source="chat",
            status="claimed",
            client_request_id=uuid.uuid4().hex,
            input_payload={"messages": [{"role": "user", "content": text}]},
            attachment_ids=[],
            priority=0,
            position=1,
            run_id=self.seeded.run_id,
        )
        self.db.add(queued)
        await self.db.commit()
        await decide_run_model(sessions, queued.id, **options)
        await self.db.delete(queued)
        await self.db.commit()
        return await self.run()

    async def run(self) -> ConversationRun:
        async with TestSession() as db:
            return await db.get_one(ConversationRun, self.seeded.run_id)

    async def config(self) -> Any:
        async with TestSession() as db:
            return await resolve_agent_context(
                db,
                self.seeded.request.conversation_id,
                self.seeded.user,
                context=self.seeded.graph.context,
                contract_chat=False,
                routed_model_id=await routed_model_id(db, self.seeded.run_id),
            )


@pytest.fixture
async def chat(db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Chat:
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db, with_child=False)
    await db.execute(
        delete(AgentMcpToolLink).where(AgentMcpToolLink.agent_id == seeded.graph.agent_id)
    )
    await db.execute(update(Conversation).values(source="ui"))
    light = Model(
        provider="anthropic", model_name="light", display_name="L", context_window=200_000
    )
    db.add(light)
    await db.commit()
    return Chat(db, seeded, light.id)


async def test_a_short_question_uses_the_light_model(chat: Chat) -> None:
    await chat.policy(mode="on")
    run = await chat.ask("안녕")
    assert run.routed_model_id == chat.light
    assert run.model_routing and run.model_routing["reason"] == "short_text"
    cfg = await chat.config()
    assert (cfg.model_name, cfg.model_id) == ("light", str(chat.light))
    assert cfg.api_key == "sk-root"


async def test_observing_changes_no_model(chat: Chat) -> None:
    await chat.policy(mode="observe")
    run = await chat.ask("안녕")
    assert run.routed_model_id is None
    assert run.model_routing and run.model_routing["tier"] == "light"
    assert not run.model_routing["applied"]
    assert (await chat.config()).model_name == chat.seeded.root_model


async def test_without_a_policy_nothing_is_written(chat: Chat) -> None:
    run = await chat.ask("안녕")
    assert (run.routed_model_id, run.model_routing) == (None, None)


async def test_a_model_the_company_turned_off_is_not_chosen(chat: Chat) -> None:
    await chat.policy(mode="on")
    tenant = await chat.db.get_one(Tenant, chat.seeded.graph.context.tenant_id)
    off: Any = {"items": [{"type": "model", "id": str(chat.light), "enabled": False}]}
    tenant.settings = {**(tenant.settings or {}), "catalog_policy": off}
    await chat.db.commit()
    run = await chat.ask("안녕")
    assert run.routed_model_id is None
    assert run.model_routing and run.model_routing["reason"] == "short_text:model_unavailable"


@pytest.mark.parametrize(
    ("days", "successor", "reason"),
    [(0, True, "retired"), (1, True, None), (-1, False, None)],
)
async def test_a_retired_model_hands_over_to_its_successor(
    chat: Chat, days: int, successor: bool, reason: str | None
) -> None:
    """No routing policy is needed. The last day itself already counts as retired."""
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(
            retires_on=datetime.now(UTC).date() + timedelta(days=days),
            successor_model_id=chat.light if successor else None,
        )
    )
    await chat.db.commit()
    run = await chat.ask("안녕")
    assert run.routed_model_id == (chat.light if reason else None)
    assert (run.model_routing or {}).get("reason") == reason
    expected = "light" if reason else chat.seeded.root_model
    assert (await chat.config()).model_name == expected


async def test_the_choice_is_made_once_and_survives_a_policy_change(chat: Chat) -> None:
    await chat.policy(mode="on")
    await chat.ask("안녕")

    def digest(cfg: Any) -> str | None:
        known = {"guardrail_resolved": True, "resolved_model_credential_id": "key"}
        return recovery_runtime_digest(replace(cfg, **known))

    before = digest(await chat.config())
    await chat.policy(mode="off", version=2)
    assert (await chat.ask("이 두 계약서를 비교해 줘")).routed_model_id == chat.light
    assert before is not None and digest(await chat.config()) == before

    async with TestSession() as db:
        await db.execute(update(ConversationRun).values(routed_model_id=None))
        await db.commit()
    assert digest(await chat.config()) != before


async def test_a_resumed_run_keeps_the_model(chat: Chat) -> None:
    await chat.policy(mode="on")
    first = await chat.ask("안녕")
    async with TestSession() as db:
        resumed, edited = (
            ConversationRun(
                conversation_id=first.conversation_id,
                agent_id=first.agent_id,
                user_id=first.user_id,
                source=source,
                status="completed",
                is_active=False,
                parent_run_id=first.id,
            )
            for source in ("resume", "regenerate")
        )
        db.add_all((resumed, edited))
        await db.commit()
        assert await routed_model_id(db, resumed.id) == chat.light
        assert await routed_model_id(db, edited.id) is None


async def test_the_classifier_is_asked_without_a_database_session(chat: Chat) -> None:
    await chat.policy(mode="on", classifier_model_id=chat.light)
    asked: list[str] = []
    open_sessions: set[AsyncSession] = set()

    @asynccontextmanager
    async def sessions() -> AsyncIterator[AsyncSession]:
        async with TestSession() as db:
            open_sessions.add(db)
            try:
                yield db
            finally:
                open_sessions.remove(db)

    async def classify(_: Any, policy: RoutingPolicy, text: str, spec: CallSpec) -> Choice:
        assert spec.run_id is None
        assert spec.origin_run_id == chat.seeded.run_id
        assert not open_sessions
        asked.append(text)
        return Choice("light", "classifier")

    run = await chat.ask("재고를 " + "아주 " * 80 + "간단히", sessions=sessions, classify=classify)
    assert len(asked) == 1 and run.routed_model_id == chat.light


async def test_classifier_checks_the_key_against_the_selected_address(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.e07_support import credential

    ctx = chat.seeded.graph.context
    key = await credential(chat.db, tenant_id=ctx.tenant_id)
    key.allowed_hosts = ["other.example.test"]
    await chat.db.execute(
        update(Model)
        .where(Model.id == chat.light)
        .values(provider="openai", base_url=URLS["openai"], default_credential_id=key.id)
    )
    await chat.db.commit()
    wire = Provider("light").install(monkeypatch)
    policy = RoutingPolicy(mode="on", classifier_model_id=chat.light)
    spec = CallSpec(
        "model_routing",
        ctx.tenant_id,
        ctx.org_id,
        ctx.user_id,
        chat.seeded.graph.agent_id,
        origin_run_id=chat.seeded.run_id,
    )

    async def classify() -> Choice:
        return await ask_classifier(TestSession, policy, "질문", spec, ledger=Notes())

    assert await classify() == Choice("standard", "classifier_unavailable")
    assert not wire.sent
    key.allowed_hosts = ["openai.example.test"]
    await chat.db.commit()
    assert await classify() == Choice("light", "classifier")
    assert wire.hosts == ["openai.example.test"]


async def test_the_classifier_call_goes_through_the_gateway(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.policy(mode="on", classifier_model_id=chat.light)
    selected = uuid.uuid4()

    class ClassifierLedger(Notes):
        async def open(self, call: RouteCall) -> Ticket:
            assert call.route.credential_id == selected
            assert call.spec.run_id is None and call.spec.origin_run_id == chat.seeded.run_id
            return await super().open(call)

    wire, notes = Provider("light").install(monkeypatch), ClassifierLedger()

    async def key(*_: Any, **__: Any) -> tuple[str, None, uuid.UUID]:
        return "sk-company", None, selected

    monkeypatch.setattr("app.services.run_model_routing.open_model_credential", key)
    await chat.db.execute(
        update(Model).where(Model.id == chat.light).values(base_url=URLS["anthropic"])
    )
    await chat.db.commit()
    text = "재고를 " + "아주 " * 80 + "간단히"
    run = await chat.ask(text, classify=partial(ask_classifier, ledger=notes))

    assert run.routed_model_id == chat.light
    assert run.model_routing and run.model_routing["reason"] == "classifier"
    assert len(wire.sent) == len(notes.closed) == 1


async def test_a_failure_leaves_the_agents_model(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.policy(mode="on")

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("catalog is down")

    monkeypatch.setattr("app.services.run_model_routing.usable_model", broken)
    assert (await chat.ask("안녕")).routed_model_id is None
    async with TestSession() as db:
        assert await db.scalar(select(ConversationRun.model_routing)) is None


async def test_classifier_switch_restores_authorized_transport_without_disabling_routing(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import httpx

    from app.config import settings
    from app.llm_authz.tokens import verify
    from app.llm_gateway.ledger import PostgresLedger
    from app.models.execution_contract import Attempt, ExecutionRequest
    from tests.authz.lease_provider_wire import one_wire_for_both_paths
    from tests.llm_gateway.fakes import ANSWERS, MODELS

    selected = uuid.uuid4()
    policy = RoutingPolicy(mode="on", classifier_model_id=chat.light)
    context = chat.seeded.graph.context
    spec = CallSpec(
        "model_routing",
        context.tenant_id,
        context.org_id,
        context.user_id,
        chat.seeded.graph.agent_id,
        origin_run_id=chat.seeded.run_id,
    )
    await chat.db.execute(
        update(Model)
        .where(Model.id == chat.light)
        .values(provider="openai", model_name=MODELS["openai"], base_url=None)
    )
    await chat.db.commit()
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    monkeypatch.setattr(
        "app.services.run_model_routing.open_model_credential",
        AsyncMock(return_value=("fixture-model-key", None, selected)),
    )
    wire: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(200, json=ANSWERS["openai"]("light"))

    async def classify() -> Choice:
        return await ask_classifier(
            TestSession, policy, "재고를 확인해 주세요.", spec, ledger=PostgresLedger(TestSession)
        )

    with one_wire_for_both_paths(monkeypatch, reply):
        with monkeypatch.context() as disabled:
            disabled.setattr(settings, "llm_gateway_callers", "followup")
            assert await classify() == Choice("light", "classifier")
        assert await classify() == Choice("light", "classifier")
    direct, restored = wire
    assert str(direct.url) == "https://api.openai.com/v1/chat/completions"
    assert direct.headers["authorization"] == "Bearer fixture-model-key"
    assert str(restored.url) == "http://gateway.test/openai/v1/chat/completions"
    grant = verify(restored.headers["authorization"].removeprefix("Bearer "))
    assert grant.credential_id == selected
    assert json.loads(direct.content) == json.loads(restored.content)
    attempts = {row.transport: row for row in await chat.db.scalars(select(Attempt))}
    assert attempts["agentgateway"].attempt_id == grant.attempt_id
    for attempt in (attempts["direct"], attempts["agentgateway"]):
        request = await chat.db.get_one(ExecutionRequest, attempt.request_id)
        assert request.origin_run_id == chat.seeded.run_id
        assert attempt.purpose == "model_routing" and attempt.outcome == "success"


@pytest.mark.parametrize("policy", [{"mode": "off"}, {"mode": "on", "org_ids": []}])
async def test_a_policy_that_excludes_this_conversation_keeps_the_agents_model(
    chat: Chat, policy: dict[str, Any]
) -> None:
    await chat.policy(**policy)
    run = await chat.ask("안녕")
    assert run.routed_model_id is None and run.model_routing is None
    assert (await chat.config()).model_name == chat.seeded.root_model
