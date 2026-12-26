"""Both conversation paths ask for permission at the point the SDK sends."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import openai
import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.lease_bound_model import LeaseSendGuard
from app.agent_runtime.lease_dispatch_permit import DispatchDeniedError
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.prepared_run_input_policy import (
    PreparedRunUnsupportedError,
    lease_model_spec_for,
    require_lease_supported,
)
from app.agent_runtime.prepared_run_inputs import OwnedModel, default_model_factory
from app.agent_runtime.prepared_run_participants import (
    build_lease_models,
    model_middleware,
    providers,
)
from app.agent_runtime.prepared_run_support import LateBoundAuthority, OnceCloser
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime.model_refusal import RefusalRetry
from app.agent_runtime.runtime_subagent_normalization import _normalize_declarative_subagents
from app.agent_runtime.stream_retry_authority import bind_stream_attempt_check
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.config import settings
from app.llm_gateway.gates import RoomPermit
from app.llm_gateway.guard import GatewayGuard
from tests.agent_runtime.test_direct_stream_retry import _config
from tests.authz import prepared_run_testkit
from tests.authz.lease_provider_wire import Wire, install_wire, status_503
from tests.llm_gateway.fakes import ANSWERS, Cut, Notes, Provider, frame, model, no_wait
from tests.rooms.test_room_runtime_dispatch_guard import _guard


def _supported() -> None:
    cfg = _config(explicit_retries=1)
    assert cfg.model_fallback_chain
    cfg.model_fallback_chain[0].update(model_id=str(uuid4()), resolved_credential_id=str(uuid4()))
    require_lease_supported(
        cfg,
        builtin_types=frozenset(),
        provider_middleware=(),
        memory_write_policy="off",
    )


def test_authorized_fallback_and_model_retry_can_use_a_prepared_chat() -> None:
    _supported()


def test_disabled_lease_gateway_keeps_the_legacy_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_gateway_callers", "chat,trigger,api")
    with pytest.raises(PreparedRunUnsupportedError, match="model_fallback"):
        _supported()


def test_subagent_cannot_construct_a_model_from_a_string() -> None:
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    with pytest.raises(ValueError, match="child_model_requires_bound_provider"):
        _normalize_declarative_subagents(
            [{"name": "reader", "model": "openai:gpt-4o", "system_prompt": "요약해 주세요."}],
            model=FakeListChatModel(responses=["확인"]),
            tools=[],
            backend=None,
            permissions=None,
            interrupt_on=None,
            skills=None,
        )


@asynccontextmanager
async def prepared(
    monkeypatch: pytest.MonkeyPatch, *, retries: int | None = None, permit_resend: bool = False
) -> AsyncIterator[tuple[Wire, Any]]:
    cfg = _config(explicit_retries=retries)
    assert cfg.model_fallback_chain
    cfg.model_fallback_chain[0].update(model_id=str(uuid4()), resolved_credential_id=str(uuid4()))
    wire = install_wire(monkeypatch)
    wire.handler = status_503
    monkeypatch.setattr("app.agent_runtime.prepared_run_support.open_dispatch_permit", wire)
    binding = prepared_run_testkit.binding()
    primary = lease_model_spec_for(cfg)
    if permit_resend:
        assert primary.gateway

        async def record(source: str | None, target: str) -> None:
            assert source == target == "openai_compatible"

        policy = RefusalRetry("allowed_providers", frozenset({"openai_compatible"}))
        primary = replace(
            primary, gateway=replace(primary.gateway, refusal=policy, on_resend=record)
        )
    specs = {"root": primary}
    authority = LateBoundAuthority()
    authority.lease = prepared_run_testkit.lease(binding, "test-token")
    closers = OnceCloser()

    def create(spec: LeaseModelSpec, guard: LeaseSendGuard) -> OwnedModel:
        assert isinstance(guard, GatewayGuard)
        assert guard.spec.run_id == binding.run_id and guard.spec.agent_id == binding.agent_id
        return default_model_factory(spec, replace(guard, sleep=no_wait, ledger=Notes()))

    try:
        candidates = build_lease_models(
            specs,
            binding=binding,
            authority=authority,
            session_factory=cast(Any, None),
            factory=create,
            closers=closers,
        )
        assert [entry.role for entry in providers("root", specs)] == ["primary", "fallback:0"]
        agent = create_agent(
            candidates["root"][0],
            middleware=model_middleware(specs, candidates)["root"],
            checkpointer=InMemorySaver(),
        )
        yield wire, agent
    finally:
        await closers()


QUESTION = {"messages": [HumanMessage(content="실행해 주세요.")]}
THREAD = {"configurable": {"thread_id": "lease"}}


@pytest.mark.parametrize(("retries", "first", "second"), [(None, 3, 2), (1, 2, 2), (0, 1, 1)])
async def test_each_lease_send_has_its_own_permit_even_when_switching_models(
    monkeypatch: pytest.MonkeyPatch, retries: int | None, first: int, second: int
) -> None:
    admissions = []

    async def owner(prepared: bool) -> None:
        admissions.append(prepared)

    async with prepared(monkeypatch, retries=retries) as (wire, agent):
        with bind_stream_attempt_check(owner), pytest.raises(openai.InternalServerError):
            await agent.ainvoke(QUESTION, THREAD, durability="sync")
        assert wire.hosts == ["gateway.test"] * first + ["fallback.test"] * second
        assert all(admissions) and len(admissions) == wire.sends == wire.opened
        assert wire.permit_descriptors() == [
            *(["provider:root:primary:openai_compatible:gpt-4o-mini"] * first),
            *(["provider:root:fallback:0:openai_compatible:gpt-4o"] * second),
        ]


async def test_a_permitted_refusal_resend_ends_even_on_a_busy_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with prepared(monkeypatch, permit_resend=True) as (wire, agent):

        def response(request: Any, lib: Any) -> Any:
            if request.url.host == "gateway.test":
                return lib.Response(
                    400, json={"error": {"code": "content_filter", "message": "filtered"}}
                )
            return status_503(request, lib)

        wire.handler = response
        with pytest.raises(openai.InternalServerError):
            await agent.ainvoke(QUESTION, THREAD, durability="sync")
        assert wire.hosts == ["gateway.test", "fallback.test"]
        assert wire.sends == wire.opened


@pytest.mark.parametrize("prefix", ["", "첫 문장"])
async def test_a_recorded_stream_verdict_is_final_even_if_the_transport_then_fails(
    monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    async with prepared(monkeypatch, permit_resend=True) as (wire, agent):
        end = frame()
        end["choices"][0]["finish_reason"] = "content_filter"
        script = Provider([frame(prefix), end, Cut], [frame("두 번째 응답"), "[DONE]"])
        wire.handler = lambda request, lib: script.answer(lib)(request)
        async for _ in agent.astream(QUESTION, THREAD, stream_mode="messages", durability="sync"):
            pass
        assert wire.hosts == ["gateway.test"]
        assert wire.sends == wire.opened


async def test_a_lease_revoked_during_backoff_prevents_the_next_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with prepared(monkeypatch) as (wire, agent):
        wire.deny_from = 2
        with pytest.raises(DispatchDeniedError, match="organization_archived"):
            await agent.ainvoke(QUESTION, THREAD, durability="sync")
        assert wire.hosts == ["gateway.test"]
        assert wire.sends == wire.opened


async def test_a_lease_can_switch_to_its_bound_fallback_on_a_retired_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with prepared(monkeypatch) as (wire, agent):

        def answer(request: Any, lib: Any) -> Any:
            if request.url.host == "gateway.test":
                return lib.Response(404, json={"error": {"message": "model unavailable"}})
            return lib.Response(200, json=ANSWERS["openai"]("완료"))

        wire.handler = answer
        result = await agent.ainvoke(QUESTION, THREAD, durability="sync")
        assert result["messages"][-1].text == "완료"
        assert wire.hosts == ["gateway.test", "fallback.test"]
        assert wire.sends == wire.opened


async def test_a_lease_does_not_resend_or_switch_after_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with prepared(monkeypatch) as (wire, agent):
        script = Provider([frame("가"), Cut])
        wire.handler = lambda request, lib: script.answer(lib)(request)
        with pytest.raises(PartialModelStreamError):
            async for _ in agent.astream(
                QUESTION, THREAD, stream_mode="messages", durability="sync"
            ):
                pass
        assert wire.hosts == ["gateway.test"]
        assert wire.sends == wire.opened


@pytest.mark.parametrize("revoke", [True, False])
async def test_room_reauthorization_is_inside_the_send_boundary(
    monkeypatch: pytest.MonkeyPatch, revoke: bool
) -> None:
    wire = Provider(503, "완료").install(monkeypatch)
    guard = _guard()
    selected = uuid4()
    granted = []

    async def verify(self: RoomCallGuard, **kwargs: Any) -> None:
        assert kwargs.get("before_model") and kwargs.get("model_id") == selected
        if revoke and wire.sent:
            raise PermissionError("room_access_revoked")
        granted.append(selected)

    monkeypatch.setattr(RoomCallGuard, "verify", verify)
    candidate = guard.model(model("openai", permit_opener=RoomPermit(guard, selected)), selected)
    if revoke:
        with pytest.raises(PermissionError, match="room_access_revoked"):
            await candidate.ainvoke("인사")
        assert wire.hosts == ["openai.example.test"]
    else:
        answer = await candidate.ainvoke("인사")
        assert answer.text == "완료"
        assert wire.hosts == ["openai.example.test", "openai.example.test"]
    assert len(granted) == len(wire.sent)


@pytest.mark.parametrize("reason", ["busy", "refused", "authorized_repeat"])
async def test_the_prepared_graph_pins_and_dispatches_a_real_authorized_fallback(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    from app.agent_runtime.prepared_run_dispatch import handle_for, invoke_prepared
    from app.models.agent import Agent
    from app.models.conversation_run import ConversationRun
    from app.models.model import Model
    from app.models.organization import Tenant
    from app.services.agent_execution_runtime import materialize_prepared_execution
    from tests.authz import prepared_adapter_testkit as adapter
    from tests.authz import prepared_materialization_testkit as kit
    from tests.conftest import TestSession

    kit.fresh_registry(monkeypatch)
    adapter.patch_keys(monkeypatch)
    monkeypatch.setattr("app.database.async_session", TestSession)
    seeded = await adapter.seed(db, provider="openai", admit_chat=True, with_child=False)
    agent = await db.get_one(Agent, seeded.graph.agent_id)
    primary = await db.get_one(Model, agent.model_id)
    primary.base_url = "https://openai.example.test/v1"
    primary.supports_function_calling = True
    backup = Model(
        model_name="gpt-4o-mini",
        provider="openai",
        display_name="예비 모델",
        base_url=primary.base_url,
        supports_function_calling=True,
        context_window=128000,
    )
    db.add(backup)
    await db.flush()
    agent.model_fallback_list = [str(backup.id)]
    agent.middleware_configs = [{"type": "model_retry", "params": {"max_retries": 0}}]
    if reason == "authorized_repeat":
        tenant = await db.get_one(Tenant, seeded.graph.context.tenant_id)
        tenant.settings = {
            **(tenant.settings or {}),
            "model_refusal_retry": {"mode": "same_provider"},
        }
    await db.commit()
    refusal = (400, {"code": "content_filter", "message": "filtered"})
    wire = Provider(503 if reason == "busy" else refusal, "완료").install(monkeypatch)

    async def schedule(_lease: Any) -> None:
        assert not wire.sent

    resolver = adapter.resolver(seeded, tmp_path)
    seams = replace(kit.seams(kit.ScriptedFactory({})), model_factory=default_model_factory)
    lease = await materialize_prepared_execution(
        seeded.request, prepare_inputs=resolver, schedule=schedule, seams=seams
    )
    assert "provider:root:fallback:0:openai:gpt-4o-mini" in lease.descriptor_ids
    assert resolver.execution_cfg and resolver.execution_cfg.model_fallback_chain is None
    result = await invoke_prepared(handle_for(lease))
    sent = [body["model"] for _, body, _ in wire.sent]
    if reason == "refused":
        assert sent == [seeded.root_model]
    else:
        assert result["messages"][-1].text == "완료"
        assert sent == [seeded.root_model, "gpt-4o-mini"]
    async with TestSession() as check:
        run = await check.get_one(ConversationRun, seeded.run_id)
        assert bool((run.metadata_json or {}).get("refusal_retried")) == (
            reason == "authorized_repeat"
        )


async def test_an_enabled_lease_does_not_repeat_a_completed_empty_response(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.messages import AIMessage

    from app.agent_runtime.prepared_run_dispatch import handle_for, invoke_prepared
    from tests.authz import prepared_adapter_testkit as adapter
    from tests.authz import prepared_materialization_testkit as kit

    def scripts(seeded: adapter.Seeded) -> dict[str, list[AIMessage]]:
        return {seeded.root_model: [AIMessage(""), AIMessage("반복")], seeded.child_model: []}

    active = await adapter.activate(db, tmp_path, monkeypatch, scripts)
    await invoke_prepared(handle_for(active.lease))
    assert [active.seeded.root_model] == kit.SENDS


async def test_room_price_change_between_sends_rechecks_the_actual_bound_model(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal

    from app.agent_runtime.runtime.models import _build_model_candidates
    from app.llm_gateway.lifetime import model_lifetime
    from app.services.room_work_budget import RoomBudgetExceeded
    from tests.conftest import TestSession
    from tests.rooms.room_prepared_fixture import seed_prepared_room

    monkeypatch.setattr("app.database.async_session", TestSession)
    _rows, priced, _room, cfg = await seed_prepared_room(db)
    wire = Provider(503).install(monkeypatch)

    async def change_quote(_delay: float) -> None:
        priced.cost_per_input_token = Decimal("0.001")
        await db.commit()

    async with model_lifetime():
        [candidate] = _build_model_candidates(cfg)
        room_guard = RoomCallGuard.for_config(cfg)
        assert room_guard is not None
        bound: Any = room_guard.model(candidate, priced.id)
        assert isinstance(bound._lease_guard, GatewayGuard)
        bound._lease_guard = replace(bound._lease_guard, sleep=change_quote)
        with pytest.raises(RoomBudgetExceeded):
            await bound.ainvoke("요청")
    assert len(wire.sent) == 1


def test_a_room_lease_authorizes_the_model_selected_by_the_fallback_descriptor() -> None:
    from app.agent_runtime.room_actor_policy import RoomActorPolicy, RoomModelConnection
    from app.agent_runtime.room_credentials import prepared_room_model_id

    main = RoomModelConnection(uuid4(), uuid4(), "openai", "main", "a", None, None, None)
    backup = RoomModelConnection(uuid4(), uuid4(), "anthropic", "backup", "b", None, None, None)
    policy = RoomActorPolicy(cast(Any, None), (main, backup), (), (), ())
    primary = "provider:root:primary:openai:main"
    fallback = "provider:root:fallback:0:anthropic:backup"
    assert prepared_room_model_id(policy, primary) == main.model_id
    assert prepared_room_model_id(policy, fallback) == backup.model_id
