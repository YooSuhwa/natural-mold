"""Builder retries are counted at the HTTP boundary even when a fallback is available."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agent_runtime.builder.sub_agents import helpers
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import chat_model
from tests.llm_gateway.fakes import SPEC, Notes, Provider, no_wait, route


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Provider:
    return Provider(503).install(monkeypatch)


@pytest.fixture
async def notes(monkeypatch: pytest.MonkeyPatch, wire: Provider):
    recorder = Notes()
    async with AsyncExitStack() as stack:

        def build(provider: str) -> Any:
            guard = GatewayGuard.of(
                CallSpec("builder", SPEC.tenant_id), route(provider), recorder, sleep=no_wait
            )
            client = chat_model(guard)
            stack.push_async_callback(client.aclose)
            return client.model

        monkeypatch.setattr(helpers, "_get_builder_model", AsyncMock(return_value=build("openai")))
        monkeypatch.setattr(
            helpers, "_get_fallback_model", AsyncMock(return_value=build("anthropic"))
        )
        yield recorder


@pytest.mark.parametrize("backup", [False, True])
async def test_builder_503_stops_after_one_shared_send_budget(
    backup: bool, notes: Notes, wire: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not backup:
        monkeypatch.setattr(helpers, "_get_fallback_model", AsyncMock(return_value=None))

    with pytest.raises(Exception, match="busy|unavailable"):
        await helpers.invoke_with_json_retry("Review", "New agent")

    expected = ["openai.example.test"] * 3
    if backup:
        expected += ["anthropic.example.test"] * 2
    assert wire.hosts == expected
    assert [send for _, _, send in notes.opened] == list(range(1, len(expected) + 1))
    assert notes.closed[-1].final


async def test_builder_reasks_for_json_after_a_malformed_answer(
    notes: Notes, wire: Provider
) -> None:
    wire.script = ["invalid", '{"name": "Guide"}']

    assert await helpers.invoke_with_json_retry("Review", "New agent") == {"name": "Guide"}

    first, second = wire.sent
    assert first[1]["messages"][-1]["content"] == "New agent"
    assert "JSON" in second[1]["messages"][-1]["content"]
    assert [send for _, _, send in notes.opened] == [1, 1]


async def test_builder_can_use_its_fallback_without_retrying_a_rejected_key(
    notes: Notes, wire: Provider
) -> None:
    wire.script = [401, '{"name": "Guide"}']
    assert await helpers.invoke_with_json_retry("Review", "New agent") == {"name": "Guide"}
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]
    assert [send for _, _, send in notes.opened] == [1, 2]


@pytest.mark.parametrize("cut", [False, True])
async def test_only_invalid_json_gets_a_new_prompt(
    cut: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage

    metadata = {"finish_reason": "length" if cut else "stop"}
    model = AsyncMock()
    model.ainvoke.side_effect = [AIMessage("Short", response_metadata=metadata)]
    monkeypatch.setattr(helpers, "_get_builder_model", AsyncMock(return_value=model))
    monkeypatch.setattr(helpers, "_get_fallback_model", AsyncMock(return_value=None))

    result = await helpers.invoke_for_text("Write a prompt", "New agent")

    assert result == (None if cut else "Short")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, wire: Provider) -> list[GatewayGuard]:
    from app.llm_gateway import system_chat

    guards: list[GatewayGuard] = []

    def guarded(spec: CallSpec, route: Any, *, limits: Any, **_: Any) -> GatewayGuard:
        guard = GatewayGuard.of(spec, route, Notes(), sleep=no_wait, limits=limits)
        guards.append(guard)
        return guard

    monkeypatch.setattr(system_chat, "guard_for_call", guarded)
    return guards


@pytest.mark.parametrize("fallback", ["none", "same", "other"])
async def test_builder_resolves_both_company_roles_for_each_graph_run(
    calls: list[GatewayGuard], wire: Provider, monkeypatch: pytest.MonkeyPatch, fallback: str
) -> None:
    from uuid import uuid4

    from langchain_core.runnables import RunnableLambda

    from app.services.system_credential_resolver import (
        ResolvedSystemModel,
        SystemModelNotConfiguredError,
    )
    from app.tenancy.checkpoint_audit import checkpoint_tenant
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.llm_gateway.fakes import MODELS, URLS

    keys = {"openai": uuid4(), "anthropic": uuid4()}
    agent_id, run_id = uuid4(), uuid4()

    async def resolve(_db: Any, role: str, *, tenant_id: Any) -> ResolvedSystemModel:
        assert tenant_id == TEST_TENANT_ID
        if role == "text_fallback" and fallback == "none":
            raise SystemModelNotConfiguredError(role)
        provider = "anthropic" if role == "text_fallback" and fallback == "other" else "openai"
        return ResolvedSystemModel(
            provider,
            MODELS[provider],
            f"fixture-{provider}",
            URLS[provider],
            tenant_credential=True,
            credential_id=keys[provider],
        )

    async def node(_: Any) -> Any:
        return await helpers.invoke_with_json_retry("Review", "New agent")

    monkeypatch.setattr(helpers, "async_session", TestSession)
    monkeypatch.setattr(helpers, "resolve_system_model", resolve)
    config: Any = {
        "configurable": {
            **checkpoint_tenant(TEST_TENANT_ID),
            "moldy_org_id": str(TEST_ORG_ID),
            "moldy_user_id": str(TEST_USER_ID),
            "moldy_agent_id": str(agent_id),
            "moldy_run_id": str(run_id),
        },
    }
    with pytest.raises(Exception, match="busy|unavailable"):
        await RunnableLambda(node).ainvoke({}, config)

    assert wire.hosts == ["openai.example.test"] * 3 + (
        ["anthropic.example.test"] * 2 if fallback == "other" else []
    )
    assert all(
        c.spec == CallSpec("builder", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, agent_id, run_id)
        and c.route.credential_id == keys[c.route.provider]
        for c in calls
    )
    assert calls[0].route.provider == "openai"
    if fallback == "other":
        assert calls[1].route.provider == "anthropic"


@pytest.mark.parametrize("purpose", ["skill_builder", "assistant"])
async def test_graph_uses_its_scoped_model_once_per_gateway_attempt(
    purpose: str, calls: list[GatewayGuard], wire: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import uuid4

    from langchain.agents import create_agent
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent_runtime import runtime_agent_preparation as prepare
    from app.agent_runtime.assistant import assistant_agent
    from app.agent_runtime.assistant.tools import helpers as assistant_tools
    from app.agent_runtime.runtime_config import AgentConfig, AssistantGraphConfig
    from app.llm_gateway.lifetime import model_lifetime
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession

    agent_id, run_id, key = uuid4(), uuid4(), uuid4()
    selected = route("openai", credential_id=key)
    context = unit_context(TEST_USER_ID)
    fields: dict[str, Any] = {
        "provider": selected.provider,
        "model_name": selected.model_name,
        "api_key": selected.api_key,
        "base_url": selected.base_url,
        "system_model_route": selected,
        "system_prompt": "Prepare an agent",
        "tools_config": [],
        "thread_id": str(uuid4()),
        "org_context": context,
        "agent_id": str(agent_id),
        "user_id": str(TEST_USER_ID),
    }
    saver = InMemorySaver()
    async with model_lifetime():
        if purpose == "skill_builder":
            cfg = AgentConfig(runtime_profile="skill_builder", **fields)
            parts = await prepare._prepare_skill_builder_components(
                cfg, is_trigger_mode=False, include_ask_user=False, run_id=str(run_id)
            )
            graph = create_agent(
                parts.model,
                tools=parts.tools,
                middleware=parts.middleware or [],
                checkpointer=saver,
            )
        else:
            monkeypatch.setattr(prepare, "tenant_session", lambda _: TestSession())
            monkeypatch.setattr(prepare, "_fenced_saver", lambda: saver)
            monkeypatch.setattr(
                assistant_tools, "get_agent_with_eager_load", AsyncMock(return_value=object())
            )
            monkeypatch.setattr(assistant_agent.settings, "skill_intake_chat_enabled", False)
            monkeypatch.setattr(assistant_agent, "build_read_tools", lambda *_: [])
            monkeypatch.setattr(assistant_agent, "build_write_tools", lambda *_, **__: [])
            monkeypatch.setattr(assistant_agent, "build_clarify_tools", lambda: [])
            cfg = AssistantGraphConfig(
                runtime_profile="assistant_edit",
                target_agent_id=uuid4(),
                compile_graph=assistant_agent.compile_assistant,
                **fields,
            )
            graph, _, _ = await prepare._prepare_agent(cfg, messages_history=[], run_id=str(run_id))

        with pytest.raises(Exception, match="busy|unavailable"):
            await graph.ainvoke(
                {"messages": [HumanMessage("Hello")]},
                {"configurable": {"thread_id": cfg.thread_id}},
                durability="sync",
            )

    assert wire.hosts == ["openai.example.test"] * 3
    assert calls[0].spec == CallSpec(
        purpose, context.tenant_id, context.org_id, context.user_id, agent_id, run_id
    )
    assert calls[0].route.credential_id == key


async def test_automatic_skill_cases_use_one_system_send(
    calls: list[GatewayGuard], wire: Provider, monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    from functools import partial
    from uuid import uuid4

    from app.agent_runtime.skill_builder import agent
    from app.models.skill import Skill
    from app.services.skill_evaluation_case_generator_llm import generate_skill_smoke_eval_payload
    from app.services.system_credential_resolver import ResolvedSystemModel
    from tests.authz.unit_scope_fixture import TEST_TENANT_ID
    from tests.llm_gateway.fakes import MODELS, URLS

    key = uuid4()
    selected = ResolvedSystemModel(
        "openai",
        MODELS["openai"],
        "fixture",
        URLS["openai"],
        tenant_credential=True,
        credential_id=key,
    )
    monkeypatch.setattr(agent, "resolve_system_model", AsyncMock(return_value=selected))
    skill = Skill(
        id=uuid4(),
        name="Generated",
        description="Notes",
        version="1.0",
        kind="package",
        tenant_id=TEST_TENANT_ID,
    )
    with pytest.raises(Exception, match="busy"):
        await generate_skill_smoke_eval_payload(
            db,
            skill=skill,
            model_builder=partial(agent.build_skill_builder_chat_model, tenant_id=TEST_TENANT_ID),
        )
    assert wire.hosts == ["openai.example.test"]
    assert calls[0].spec == CallSpec("skill_eval", TEST_TENANT_ID)
    assert calls[0].route.credential_id == key


@pytest.mark.parametrize("purpose", ["builder", "skill_builder", "assistant", "skill_eval"])
async def test_company_role_can_be_disabled_and_restored_without_changing_other_roles(
    purpose: str,
    calls: list[GatewayGuard],
    wire: Provider,
    monkeypatch: pytest.MonkeyPatch,
    db: Any,
) -> None:
    from uuid import uuid4

    from app.config import settings
    from app.llm_gateway.credentials import gateway_enabled
    from app.llm_gateway.lifetime import model_lifetime
    from app.llm_gateway.system_chat import role_model, role_route
    from app.services.system_credential_resolver import ResolvedSystemModel
    from tests.authz.unit_scope_fixture import TEST_TENANT_ID
    from tests.llm_gateway.fakes import MODELS, URLS

    company = ResolvedSystemModel(
        "openai", MODELS["openai"], "fixture", URLS["openai"], True, uuid4()
    )
    assert not gateway_enabled("skill_eval_paid")
    active = await role_route(db, TEST_TENANT_ID, company, purpose)
    assert active and active.credential_id == company.credential_id
    other = "builder" if purpose == "assistant" else "assistant"
    with monkeypatch.context() as disabled:
        disabled.setattr(settings, "llm_gateway_callers", other)
        assert await role_route(db, TEST_TENANT_ID, company, purpose) is None
        assert await role_route(db, TEST_TENANT_ID, company, other) == active
    with pytest.raises(ValueError, match="requires a tenant"):
        await role_route(db, None, company, purpose)
    assert not wire.sent

    restored = await role_route(db, TEST_TENANT_ID, company, purpose)
    assert restored == active
    assert restored is not None
    wire.script = ["복구 완료"]
    async with model_lifetime():
        answer = await role_model(CallSpec(purpose, TEST_TENANT_ID), restored).ainvoke("확인")
    assert answer.text == "복구 완료"
    [selected] = calls
    assert selected.route.credential_id == company.credential_id
    assert selected.spec.purpose == purpose


@pytest.mark.usefixtures("calls")
@pytest.mark.parametrize("purpose", ["builder", "skill_builder", "assistant"])
async def test_company_role_routes_share_the_same_five_send_budget(
    purpose: str, wire: Provider
) -> None:
    import openai
    from langchain_core.language_models import BaseChatModel

    from app.llm_gateway.lifetime import model_lifetime
    from app.llm_gateway.middleware import invoke_with_fallback
    from app.llm_gateway.system_chat import role_model

    async def ask(candidate: BaseChatModel) -> str:
        return (await candidate.ainvoke("검토해 주세요.")).text

    spec = CallSpec(purpose, SPEC.tenant_id)
    wire.script = [503] * 5 + ["전송 한도를 넘긴 응답"]
    async with model_lifetime():
        first = role_model(spec, route("openai"))
        second = role_model(spec, route("openai", base_url="https://openai.backup.test/v1"))
        with pytest.raises(openai.InternalServerError):
            await invoke_with_fallback(first, [second], ask)
    assert wire.hosts == ["openai.example.test"] * 3 + ["openai.backup.test"] * 2
