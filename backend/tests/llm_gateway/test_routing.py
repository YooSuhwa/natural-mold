"""Which model a run gets when a company turned routing on, and that it keeps it."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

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
        (Signals(" ", earlier="strong"), "standard"),
        (Signals("분석", earlier="strong", attachments=1), "strong"),
        (Signals("가" * 200), "light"),
        (Signals("가" * 3999), None),
        (Signals("가" * 4000), "strong"),
        (Signals("가" * 4000, earlier="standard", attachments=1), "strong"),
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


async def test_a_late_classifier_keeps_the_agent_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.language_models import BaseChatModel

    from app.llm_gateway import routing

    deadlines: list[float] = []
    bound = asyncio.timeout(None)

    def timeout(seconds: float) -> asyncio.Timeout:
        deadlines.append(seconds)
        return bound

    async def late(_text: str) -> None:
        bound.reschedule(asyncio.get_running_loop().time())
        await asyncio.Event().wait()

    classifier = Mock(spec=BaseChatModel)
    classifier.ainvoke = AsyncMock(side_effect=late)
    monkeypatch.setattr(routing, "asyncio", SimpleNamespace(timeout=timeout))
    assert await by_model(classifier, "재고 알려 줘") == Choice("standard", "classifier_failed")
    assert deadlines == [2.0]
    assert bound.expired()
    classifier.ainvoke.assert_awaited_once()


class Chat:
    def __init__(self, db: AsyncSession, seeded: akit.Seeded, light: uuid.UUID) -> None:
        self.db, self.seeded, self.light = db, seeded, light

    async def policy(self, **values: Any) -> None:
        tenant = await self.db.get_one(Tenant, self.seeded.graph.context.tenant_id)
        policy = RoutingPolicy(light_model_id=self.light, **values)
        tenant.settings = {**(tenant.settings or {}), SETTING: policy.model_dump(mode="json")}
        await self.db.commit()

    async def ask(
        self,
        text: str | list[dict[str, Any]],
        *,
        source: str = "chat",
        sessions: Sessions = TestSession,
        **options: Any,
    ) -> ConversationRun:
        queued = ConversationRunInput(
            conversation_id=self.seeded.request.conversation_id,
            agent_id=self.seeded.graph.agent_id,
            user_id=self.seeded.graph.context.user_id,
            source=source,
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


@pytest.mark.parametrize("mode", ["observe", "on"])
async def test_a_short_code_request_keeps_the_agent_model(chat: Chat, mode: str) -> None:
    await chat.policy(mode=mode)
    run = await chat.ask("파이썬 코드 짜 줘")
    assert run.routed_model_id is None
    assert run.model_routing and run.model_routing["tier"] == "standard"
    assert run.model_routing["reason"] == "hard_words"
    assert (await chat.config()).model_name == chat.seeded.root_model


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


@pytest.mark.parametrize(
    ("mode", "question"),
    [
        ("off", "안녕"),
        ("observe", "안녕"),
        ("on", "안녕"),
        ("on", "가" * 4000),
        ("on", "가" * 300),
    ],
)
async def test_a_retirement_replacement_takes_priority_over_routing(
    chat: Chat, mode: str, question: str
) -> None:
    successor = Model(provider="anthropic", model_name="designated", display_name="Replacement")
    chat.db.add(successor)
    await chat.db.flush()
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(retires_on=datetime.now(UTC).date(), successor_model_id=successor.id)
    )
    await chat.policy(mode=mode, strong_model_id=chat.light, classifier_model_id=chat.light)
    classify = AsyncMock(return_value=Choice("light", "classifier"))
    run = await chat.ask(question, classify=classify)
    assert (await chat.config()).model_name == successor.model_name
    assert run.routed_model_id == successor.id
    assert run.model_routing and run.model_routing["reason"] == "retired"
    assert run.model_routing["tier"] == "standard"
    classify.assert_not_awaited()
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(successor_model_id=chat.light)
    )
    await chat.db.commit()
    assert (await chat.ask(question)).routed_model_id == successor.id


@pytest.mark.parametrize("constraint", ["disabled", "expired", "context"])
async def test_routing_can_only_use_an_eligible_replacement(chat: Chat, constraint: str) -> None:
    successor = Model(provider="anthropic", model_name="unavailable", display_name="Unavailable")
    chat.db.add(successor)
    await chat.db.flush()
    today = datetime.now(UTC).date()
    if constraint == "disabled":
        tenant = await chat.db.get_one(Tenant, chat.seeded.graph.context.tenant_id)
        item = {"type": "model", "id": str(successor.id), "enabled": False}
        tenant.settings = {**(tenant.settings or {}), "catalog_policy": {"items": [item]}}
    elif constraint == "expired":
        successor.retires_on = today
    else:
        successor.context_window = 1
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(retires_on=today, successor_model_id=successor.id)
    )
    await chat.policy(mode="on")
    run = await chat.ask("안녕")
    assert run.routed_model_id == chat.light
    assert (await chat.config()).model_name == "light"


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


@pytest.mark.parametrize(
    ("window", "allowed"),
    [(None, True), (256, True), (1, False)],
)
async def test_choice_checks_estimated_input_instead_of_original_window(
    chat: Chat, window: int | None, allowed: bool
) -> None:
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(context_window=200_000)
    )
    await chat.db.execute(update(Model).where(Model.id == chat.light).values(context_window=window))
    await chat.policy(mode="on")
    run = await chat.ask("지난번에 정한 날짜를 알려 줘")
    assert run.routed_model_id == (chat.light if allowed else None)


@pytest.mark.parametrize(("vision", "allowed"), [(False, False), (None, True), (True, True)])
async def test_long_chat_with_image_requires_a_capable_model(
    chat: Chat, vision: bool | None, allowed: bool
) -> None:
    await chat.db.execute(
        update(Model).where(Model.id == chat.light).values(supports_vision=vision)
    )
    await chat.policy(mode="on", strong_model_id=chat.light)
    message = [
        {"type": "text", "text": "그림" * 2000},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ]
    run = await chat.ask(message)
    assert run.routed_model_id == (chat.light if allowed else None)


async def test_expired_candidates_are_unavailable(chat: Chat) -> None:
    await chat.db.execute(
        update(Model).where(Model.id == chat.light).values(retires_on=datetime.now(UTC).date())
    )
    await chat.policy(mode="on")
    assert (await chat.ask("안녕")).routed_model_id is None


async def test_observe_savings_use_the_original_cache_prices_and_exclude_other_tenants(
    chat: Chat,
) -> None:
    from decimal import Decimal
    from uuid import uuid4

    from app.models.conversation_run_metrics import ConversationRunMetrics
    from app.models.spend_event import SpendEvent
    from app.services.tenants.model_routing import routing_summary

    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(
            cost_per_input_token=Decimal(".01"),
            cost_per_output_token=Decimal(".03"),
            cost_per_cache_read_token=Decimal(".002"),
            cost_per_cache_write_token=Decimal(".012"),
        )
    )
    await chat.db.execute(
        update(Model)
        .where(Model.id == chat.light)
        .values(
            cost_per_input_token=Decimal(".005"),
            cost_per_output_token=Decimal(".02"),
            cost_per_cache_read_token=0,
            cost_per_cache_write_token=Decimal(".01"),
        )
    )
    await chat.policy(mode="observe")
    run = await chat.ask("안녕")
    assert run.routed_model_id is None
    tenant_id = chat.seeded.graph.context.tenant_id
    chat.db.add(
        ConversationRunMetrics(
            run_id=run.id,
            usage_complete=True,
            prompt_tokens=100,
            completion_tokens=10,
            cache_read_tokens=30,
            cache_creation_tokens=10,
        )
    )
    chat.db.add(
        SpendEvent(
            tenant_id=tenant_id,
            event_id=uuid4(),
            purpose="model_routing",
            cost_usd=Decimal("0.001"),
        )
    )
    await chat.db.execute(update(Model).values(cost_per_input_token=Decimal(".001")))
    await chat.db.commit()
    summary = await routing_summary(chat.db, tenant_id, 14)
    assert summary.runs == summary.priced_runs == 1
    assert summary.by_tier[0].tier == "light"
    assert summary.by_tier[0].reason == "short_text"
    assert summary.saved_usd == pytest.approx(0.48)
    assert summary.classifier_usd == pytest.approx(0.001)
    assert (await routing_summary(chat.db, uuid4(), 14)).runs == 0


async def test_model_with_tools_must_support_function_calling(chat: Chat) -> None:
    from app.models.agent_subagent import AgentSubAgentLink

    chat.db.add(
        AgentSubAgentLink(
            parent_agent_id=chat.seeded.graph.agent_id, sub_agent_id=chat.seeded.child_agent_id
        )
    )
    await chat.db.execute(
        update(Model).where(Model.id == chat.light).values(supports_function_calling=False)
    )
    await chat.policy(mode="on", strong_model_id=chat.light)
    run = await chat.ask("가" * 4000)
    assert run.routed_model_id is None
    assert run.model_routing and run.model_routing["reason"] == "long_text:model_unavailable"


async def test_comparison_samples_only_current_consented_light_runs_and_sends_via_gateway(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal
    from uuid import uuid4

    from app.exceptions import AppError
    from app.models.organization import TenantRoleGrant
    from scripts import compare_routed_answers as comparisons
    from tests.authz.e07_support import credential

    db = chat.db
    ctx = chat.seeded.graph.context
    with pytest.raises(AppError, match="회사 관리"):
        await comparisons.authorize(db, ctx)
    db.add(TenantRoleGrant(tenant_id=ctx.tenant_id, user_id=ctx.user_id, role="admin"))
    judge = Model(provider="openai", model_name="judge", display_name="Judge")
    db.add(judge)
    await db.flush()
    await db.execute(
        update(Model).values(
            cost_per_input_token=Decimal(".000001"), cost_per_output_token=Decimal(".000002")
        )
    )
    await chat.policy(mode="observe", strong_model_id=judge.id)
    run = await chat.ask("가상 질문")
    await db.execute(
        update(ConversationRun)
        .where(ConversationRun.id == run.id)
        .values(source="chat", status="completed", is_active=False)
    )
    db.add(
        ConversationRunInput(
            conversation_id=run.conversation_id,
            user_id=ctx.user_id,
            agent_id=run.agent_id,
            run_id=run.id,
            source="chat",
            status="claimed",
            client_request_id=uuid4().hex,
            input_payload={"messages": [{"role": "user", "content": "가상 질문"}]},
            position=1,
        )
    )
    await db.commit()
    _, policy = await comparisons.authorize(db, ctx)
    ids, observed = await comparisons.sample_runs(db, ctx, policy)
    assert ids == [run.id] and observed.runs == 1
    assert not (await comparisons.sample_runs(db, replace(ctx, org_id=uuid4()), policy))[0]
    assert not (await comparisons.sample_runs(db, replace(ctx, tenant_id=uuid4()), policy))[0]
    assert not (await comparisons.sample_runs(db, ctx, policy.model_copy(update={"version": 2})))[0]

    selected = await credential(db, tenant_id=ctx.tenant_id)
    judge.base_url = URLS["openai"]
    judge.default_credential_id = selected.id
    selected.allowed_hosts = ["other.example.test"]
    await db.commit()
    resolve = comparisons.open_model_credential

    async def fake_key(*args: Any, **kwargs: Any):
        if kwargs["credential_id"] == selected.id:
            return await resolve(*args, **kwargs)
        return "fake", URLS[kwargs["provider"]], uuid4()

    ledger = Notes()
    monkeypatch.setattr(comparisons, "open_model_credential", fake_key)
    monkeypatch.setattr(comparisons, "PostgresLedger", lambda **_: ledger)
    wire = Provider("가상 답변").install(monkeypatch)
    with pytest.raises(comparisons.ComparisonError, match="사용 가능한"):
        await comparisons.prepare_case(db, ctx, policy, run.id, comparisons.Budget(Decimal("2")))
    assert not wire.sent
    selected.allowed_hosts = ["openai.example.test"]
    await db.commit()
    case = await comparisons.prepare_case(db, ctx, policy, run.id, comparisons.Budget(Decimal("2")))
    assert (case.question, case.light, case.judge) == ("가상 질문", chat.light, judge.id)
    assert await case.answer(case.light, comparisons.ANSWER, case.question, 100) == "가상 답변"
    assert ledger.closed and not ledger.abandoned
    await chat.policy(mode="off")
    with pytest.raises(ValueError, match="기록만"):
        await comparisons.prepare_case(db, ctx, policy, run.id, comparisons.Budget(Decimal("2")))


async def test_turning_off_during_classification_keeps_the_agent_model(chat: Chat) -> None:
    await chat.policy(mode="on", classifier_model_id=chat.light)

    async def disable(*args: Any) -> Choice:
        await chat.policy(mode="off", version=2)
        return Choice("light", "classifier")

    run = await chat.ask("가" * 250, classify=disable)
    assert run.routed_model_id is None
    assert (await chat.config()).model_name == chat.seeded.root_model


@pytest.mark.parametrize(
    ("surface", "source"), [("api", "chat"), ("trigger", "chat"), ("ui", "resume")]
)
async def test_a_successor_only_starts_new_interactive_questions(
    chat: Chat, surface: str, source: str
) -> None:
    await chat.db.execute(update(Conversation).values(source=surface))
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(retires_on=datetime.now(UTC).date(), successor_model_id=chat.light)
    )
    await chat.policy(mode="on", classifier_model_id=chat.light)
    classify = AsyncMock(return_value=Choice("light", "classifier"))
    run = await chat.ask("가" * 300, source=source, classify=classify)
    assert run.routed_model_id is None and run.model_routing is None
    classify.assert_not_awaited()


@pytest.mark.parametrize("incompatible", ["image", "tool"])
async def test_retired_model_never_selects_an_incompatible_successor(
    chat: Chat, incompatible: str
) -> None:
    from app.models.agent_subagent import AgentSubAgentLink
    from app.services.tenants.model_routing import routing_summary

    message: str | list[dict[str, Any]] = "자료를 요약해 줘"
    if incompatible == "image":
        message = [
            {"type": "text", "text": message},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        ]
    else:
        chat.db.add(
            AgentSubAgentLink(
                parent_agent_id=chat.seeded.graph.agent_id, sub_agent_id=chat.seeded.child_agent_id
            )
        )
    await chat.db.execute(
        update(Model)
        .where(Model.id == chat.light)
        .values(
            supports_vision=incompatible != "image",
            supports_function_calling=incompatible != "tool",
        )
    )
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(retires_on=datetime.now(UTC).date(), successor_model_id=chat.light)
    )
    await chat.policy(mode="off")
    run = await chat.ask(message)
    assert run.routed_model_id is None
    assert run.model_routing and run.model_routing["reason"] == "retired:model_unavailable"
    assert not run.model_routing["applied"]
    summary = await routing_summary(chat.db, chat.seeded.graph.context.tenant_id, 14)
    assert summary.runs == 0 and not summary.by_tier


@pytest.mark.parametrize("revoked", [False, True])
async def test_recovery_reuses_the_designated_successor_only_while_still_allowed(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    from app.chat_recovery.identity import PREPARATION_DIGEST, pin_recovery_digest
    from app.config import settings
    from app.guardrails.pinning import pin_run_guardrails
    from app.models.conversation_run import utc_now_naive
    from app.services import conversation_run_recovery as recovery
    from app.services.conversation_run_task_registry import RunTaskRegistry
    from app.services.tenants.model_routing import routing_summary

    context = chat.seeded.graph.context
    credential = str(uuid.uuid4())
    monkeypatch.setattr(
        "app.services.conversation_agent_context.resolved_llm_credential_id",
        lambda: credential,
    )
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    successor = Model(provider="anthropic", model_name="designated", display_name="지정 모델")
    chat.db.add(successor)
    await chat.db.flush()
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(retires_on=datetime.now(UTC).date(), successor_model_id=successor.id)
    )
    await chat.policy(mode="on", strong_model_id=chat.light)
    first = await chat.ask("가" * 4000)
    cfg = await chat.config()
    assert first.routed_model_id == successor.id and cfg.model_name == "designated"
    summary = await routing_summary(chat.db, context.tenant_id, 14)
    assert summary.runs == 0
    run = await chat.db.get_one(ConversationRun, first.id, populate_existing=True)
    run.tenant_id, run.org_id = context.tenant_id, context.org_id
    run.runtime_policy_hash = cfg.runtime_policy.policy_hash
    run.status, run.owner_generation, run.owner_token = "running", 1, uuid.uuid4()
    run.started_at = run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    await chat.db.commit()
    pins = await pin_run_guardrails(
        chat.db,
        run_id=run.id,
        conversation_id=run.conversation_id,
        context=context,
        agent_id=run.agent_id,
        runtime_profile=cfg.runtime_profile,
        resume=False,
    )
    pinned = replace(
        cfg,
        guardrail_rules=pins.rules,
        guardrail_resolved=True,
        tool_risk=pins.tool_risk,
        legacy_document_approval=pins.legacy_document_approval,
        conversation_gate=pins.conversation_gate,
    )
    assert pin_recovery_digest(run, pinned)
    run.metadata_json = {**(run.metadata_json or {}), PREPARATION_DIGEST: "1" * 64}
    await chat.db.execute(
        update(Model)
        .where(Model.model_name == chat.seeded.root_model)
        .values(successor_model_id=chat.light)
    )
    if revoked:
        tenant = await chat.db.get_one(Tenant, context.tenant_id)
        item = {"type": "model", "id": str(successor.id), "enabled": False}
        tenant.settings = {**(tenant.settings or {}), "catalog_policy": {"items": [item]}}
    await chat.policy(mode="off", version=2)
    start = AsyncMock()
    monkeypatch.setattr(recovery, "start_conversation_run", start)
    monkeypatch.setattr(recovery, "resolve_recovery_checkpoint", AsyncMock(return_value="saved"))
    await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=run.id,
    )
    recovered = await chat.run()
    assert recovered.routed_model_id == successor.id
    if revoked:
        assert recovered.status == "failed" and recovered.error_code == "recovery_policy_changed"
        start.assert_not_awaited()
    else:
        assert (recovered.status, recovered.error_code, recovered.owner_generation) == (
            "running",
            None,
            2,
        )
        assert start.await_args is not None
        resumed = start.await_args.kwargs["cfg"]
        assert (resumed.model_id, resumed.checkpoint_id) == (str(successor.id), "saved")


async def test_classifier_tracks_both_supported_transports_under_the_old_caller_setting(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import httpx2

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
    wire: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        wire.append(request)
        return httpx2.Response(200, json=ANSWERS["openai"]("light"))

    async def classify() -> Choice:
        return await ask_classifier(
            TestSession, policy, "재고를 확인해 주세요.", spec, ledger=PostgresLedger(TestSession)
        )

    with one_wire_for_both_paths(monkeypatch, reply):
        with monkeypatch.context() as disabled:
            disabled.setenv("LLM_GATEWAY_CALLERS", "followup")
            disabled.setattr(settings, "llm_gateway_transport", "direct")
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
