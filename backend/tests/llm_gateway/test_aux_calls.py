"""Auxiliary sends carry their own purpose, price and connection."""

from __future__ import annotations

from contextlib import aclosing
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.llm_gateway import transports
from app.llm_gateway.contracts import CallSpec, NullLedger
from app.llm_gateway.transports import agentgateway
from app.models.model import Model
from tests.llm_gateway.fakes import SPEC, Provider, route


@pytest.mark.parametrize(
    ("endpoint", "secret", "missing"),
    [
        ("", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        (" ", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        ("http://gateway/path", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        ("http://gateway:4000", "", "LLM_AUTHZ_TOKEN_SECRET"),
        ("http://gateway:4000", "t" * 31, "LLM_AUTHZ_TOKEN_SECRET"),
        ("http://gateway:4000", " " * 32, "LLM_AUTHZ_TOKEN_SECRET"),
    ],
)
def test_missing_transport_config_stops_startup(endpoint: str, secret: str, missing: str):
    with pytest.raises(ValidationError, match=missing):
        Settings(
            llm_gateway_transport="agentgateway",
            llm_agentgateway_url=endpoint,
            llm_authz_token_secret=secret,
        )


def test_worker_can_use_agentgateway_without_the_authorizers_private_secret():
    Settings(
        llm_gateway_transport="agentgateway",
        llm_agentgateway_url="http://llm-gateway:4000",
        llm_authz_token_secret="t" * 32,
        llm_authz_gateway_secret="",
    )


def test_origin_does_not_make_a_call_depend_on_a_running_conversation():
    call = CallSpec("followup", SPEC.tenant_id, SPEC.org_id, SPEC.user_id, origin_run_id=uuid4())
    assert call.source_kind == "llm_call"
    assert call.run_id is None


def test_default_selection_and_explicit_rollback(monkeypatch: pytest.MonkeyPatch):
    from app.llm_gateway.credentials import gateway_enabled

    for purpose in (
        "followup",
        "room_router",
        "private_chat",
        "memory",
        "workflow_edit",
        "workflow_node",
        "model_routing",
    ):
        assert gateway_enabled(purpose)
    assert settings.llm_gateway_reserve == "enforce"
    monkeypatch.setattr(settings, "llm_gateway_callers", "room_router, memory  ")
    assert gateway_enabled("memory")
    assert not gateway_enabled("room")
    assert not gateway_enabled("followup")
    monkeypatch.setattr(settings, "llm_gateway_callers", "")
    assert not gateway_enabled("memory")


def test_model_route_uses_selected_credential_and_rates():
    from app.llm_gateway.credentials import model_route

    selected = uuid4()
    catalog = Model(
        id=uuid4(),
        provider="openai",
        model_name="test",
        default_credential_id=uuid4(),
        cost_per_input_token=Decimal("0.00001"),
        cost_per_output_token=Decimal("0.00002"),
        cost_per_cache_read_token=Decimal("0.000003"),
        cost_per_cache_write_token=Decimal("0.000014"),
        max_output_tokens=1200,
    )
    target = model_route(catalog, "test", credential_id=selected)
    assert target.credential_id == selected
    assert target.model_id == catalog.id
    assert target.max_output_tokens == 1200
    assert target.input_price == catalog.cost_per_input_token
    assert target.output_price == catalog.cost_per_output_token
    assert target.cache_read_price == catalog.cost_per_cache_read_token
    assert target.cache_write_price == catalog.cost_per_cache_write_token


def test_limit_is_in_bytes_and_includes_64_mib():
    limit = 64 * 1024 * 1024
    agentgateway.check_body_size(b"x" * limit)
    with pytest.raises(agentgateway.BodyTooLarge):
        agentgateway.check_body_size(b"x" * (limit + 1))


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_over_limit_reaches_neither_authorizer_nor_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str
):
    from app.llm_gateway.credentials import guard_for_call

    wire = Provider("no").install(monkeypatch)
    monkeypatch.setattr(agentgateway, "MAX_BODY_BYTES", 64)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", f"http://{provider}.example.test")

    async def issue(*args):
        return "not-a-key"

    guard = guard_for_call(
        SPEC,
        replace(route(provider), base_url=None),
        ledger=NullLedger(),
        issue_token=issue,
    )
    async with aclosing(transports.chat_model(guard)) as owned:
        with pytest.raises(agentgateway.BodyTooLarge):
            await owned.model.ainvoke("한글" * 50)
    assert not wire.sent


@pytest.mark.parametrize(
    ("purpose", "limit"),
    [
        ("followup", 1),
        ("private_chat", 1),
        ("room_router", 1),
        ("model_routing", 1),
        ("memory", 3),
        ("workflow_node", 3),
        ("workflow_edit", 3),
    ],
)
async def test_each_auxiliary_purpose_applies_its_send_limit(monkeypatch, purpose, limit):
    from openai import InternalServerError

    from app.llm_gateway import credentials
    from tests.llm_gateway.fakes import Notes, no_wait

    wire = Provider(503).install(monkeypatch)
    notes = Notes()
    guard = credentials.guard_for_call
    monkeypatch.setattr(
        credentials,
        "guard_for_call",
        lambda *args, **kwargs: guard(*args, **kwargs, sleep=no_wait),
    )
    spec = replace(SPEC, purpose=purpose)
    async with credentials.auxiliary_chat(spec, route(), enabled=True, ledger=notes) as chat:
        with pytest.raises(InternalServerError):
            await chat.ainvoke("공급자 점검 중")
    assert len(wire.sent) == limit
    assert [outcome.final for outcome in notes.closed] == [False] * (limit - 1) + [True]


@pytest.mark.parametrize("recording", ["answer", "cut_tool_call"])
async def test_recorded_reply_preserves_request_and_old_price(monkeypatch, recording):
    import json

    import httpx

    from app.llm_gateway.credentials import auxiliary_chat, model_route
    from app.llm_gateway.ledger import price
    from app.services.followup_usage import system_model_usage
    from tests.authz.lease_provider_wire import one_wire_for_both_paths
    from tests.llm_contract.recordings import RECORDED
    from tests.llm_gateway.fakes import URLS, Notes

    scenario = RECORDED[recording]
    model = Model(
        provider="openai_compatible",
        model_name=scenario["request"]["model"],
        base_url=URLS["openai"],
        cost_per_input_token=Decimal("0.00001000"),
        cost_per_output_token=Decimal("0.00002000"),
    )
    target = model_route(model, "fixture")
    spec = replace(SPEC, purpose="followup", max_output_tokens=1024)
    bodies = []

    def reply(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(scenario["status"], json=scenario["response"])

    notes = Notes()
    with one_wire_for_both_paths(monkeypatch, reply):
        async with auxiliary_chat(spec, target, enabled=False, max_tokens=1024) as old:
            prior = await old.ainvoke("회의 일정을 알려주세요")
        async with auxiliary_chat(
            spec, target, enabled=True, ledger=notes, max_tokens=1024
        ) as current:
            answer = await current.ainvoke("회의 일정을 알려주세요")

    previous, after = bodies
    assert previous == after
    assert prior.content == answer.content and prior.tool_calls == answer.tool_calls
    expected = system_model_usage(prior, model)
    assert expected and expected["estimated_cost"]
    [result] = notes.closed
    assert result.usage
    assert (result.usage.tokens_in, result.usage.tokens_out) == (
        expected["prompt_tokens"],
        expected["completion_tokens"],
    )
    assert price(target, result.usage) == (
        Decimal(str(expected["estimated_cost"])).quantize(Decimal("0.00000001")),
        "catalog",
    )


@pytest.fixture
async def system_catalog(db, monkeypatch):
    from unittest.mock import AsyncMock

    from app.services.system_credential_resolver import ResolvedSystemModel
    from tests.authz.unit_scope_fixture import ensure_unit_scope
    from tests.conftest import TestSession, override_get_current_user
    from tests.llm_gateway.fakes import MODELS, URLS

    await ensure_unit_scope(db, await override_get_current_user())
    model = Model(
        display_name="모의 모델",
        provider="openai",
        model_name=MODELS["openai"],
        base_url=URLS["openai"],
        cost_per_input_token=Decimal("0.003"),
        cost_per_output_token=Decimal("0.01"),
    )
    db.add(model)
    await db.commit()
    resolved = ResolvedSystemModel("openai", model.model_name, "fixture", model.base_url)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(
        "app.services.system_credential_resolver.resolve_system_model",
        AsyncMock(return_value=resolved),
    )
    return model


async def _assert_spend(db, model, purpose, *, sends=1):
    from sqlalchemy import select

    from app.models.daily_spend_user import DailySpendUser
    from app.models.execution_contract import Attempt, Reservation
    from app.models.spend_event import SpendEvent
    from app.models.token_usage import TokenUsage
    from tests.conftest import TEST_USER_ID

    assert await db.scalar(select(TokenUsage.id)) is None
    events = (await db.scalars(select(SpendEvent))).all()
    assert len(events) == sends
    for event in events:
        assert (event.purpose, event.user_id, event.model_id) == (purpose, TEST_USER_ID, model.id)
        assert (event.tokens_in, event.tokens_out, event.cost_usd) == (10, 4, Decimal("0.07"))
    [daily] = (await db.scalars(select(DailySpendUser))).all()
    assert daily.request_count == sends and daily.total_cost_usd == Decimal("0.07") * sends
    assert (await db.scalars(select(Reservation.state))).all() == ["settled"] * sends
    assert (await db.scalars(select(Attempt.purpose))).all() == [purpose] * sends


async def test_old_memory_jobs_and_origin_aware_jobs_are_booked_once(
    db, monkeypatch, system_catalog
):
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from app.jobs.context import JobContext
    from app.models.execution_contract import ExecutionRequest
    from app.services import memory_consolidation
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.test_memory_consolidation import _add, _enable, _record

    await _enable(db)
    await _add(db, _record("메모 하나"), _record("메모 둘"))
    wire = Provider("{}").install(monkeypatch)
    origin = uuid4()
    for fields in ({}, {"origin_run_id": str(origin)}):
        result = await memory_consolidation._run_job(
            JobContext(
                job_id=uuid4(),
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                actor_id=None,
                type=memory_consolidation.CONSOLIDATE_JOB,
                attempt=1,
                payload={"user_id": str(TEST_USER_ID), "org_id": str(TEST_ORG_ID), **fields},
                session=TestSession,
                _progress=AsyncMock(),
            )
        )
        assert result["outcome"] == "ok"
    assert len(wire.sent) == 2
    assert set(await db.scalars(select(ExecutionRequest.origin_run_id))) == {None, origin}
    await _assert_spend(db, system_catalog, "memory", sends=2)


def _tool_replies(monkeypatch, tool, *arguments):
    import json

    from tests.llm_gateway.fakes import ANSWERS

    original = ANSWERS["openai"]

    def reply(raw):
        item = original("")
        choice = item["choices"][0]
        choice["finish_reason"] = "tool_calls"
        choice["message"]["tool_calls"] = [
            {"id": "call_1", "type": "function", "function": {"name": tool, "arguments": raw}}
        ]
        return item

    monkeypatch.setitem(ANSWERS, "openai", reply)
    return Provider(*(json.dumps(value) for value in arguments)).install(monkeypatch)


async def test_workflow_schema_repair_is_a_separate_send_without_a_third_legacy_charge(
    db, monkeypatch, system_catalog
):
    from app.workflows.definition import LlmNode
    from app.workflows.node_steps import OUTPUT_TOOL, run_model_node
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession
    from tests.workflow_fixtures import CLASSIFY_SCHEMA, text

    result = {"category": "other", "urgent": False}
    wire = _tool_replies(monkeypatch, OUTPUT_TOOL, {}, result)
    node = LlmNode.model_validate(
        {
            "id": "categorize",
            "type": "llm",
            "prompt": [text("요청 분류하기")],
            "output_schema": CLASSIFY_SCHEMA,
        }
    )
    answer = await run_model_node(unit_context(TEST_USER_ID), node, {}, session=TestSession)
    assert answer.output == result
    assert len(wire.sent) == 2
    await _assert_spend(db, system_catalog, "workflow_node", sends=2)


async def test_workflow_assist_charges_the_runner_once(db, monkeypatch, system_catalog, client):
    from app.workflows.ai_edit import TOOL_NAME
    from tests.test_workflow_ai_edit import _assist, _create

    question = {"kind": "question", "message": "제목은 무엇인가요?"}
    wire = _tool_replies(monkeypatch, TOOL_NAME, question)
    workflow = await _create(client)
    proposal = await _assist(db, workflow, "문서 처리")
    assert (proposal.kind, proposal.message) == ("question", question["message"])
    assert len(wire.sent) == 1
    await _assert_spend(db, system_catalog, "workflow_edit")


@pytest.mark.parametrize("purpose", ["memory", "workflow_node", "workflow_edit"])
async def test_auxiliary_caller_switch_keeps_the_request_and_restores_metering(
    db, monkeypatch, purpose, system_catalog
):
    import json

    import httpx
    from langchain_core.messages import HumanMessage
    from sqlalchemy import select

    from app.llm_gateway.credentials import gateway_enabled
    from app.models.execution_contract import Attempt, Reservation
    from app.models.spend_event import SpendEvent
    from app.services.memory_consolidation import system_model_call
    from app.workflows import ai_edit, node_steps
    from tests.authz.lease_provider_wire import one_wire_for_both_paths
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.llm_gateway.fakes import ANSWERS
    from tests.workflow_fixtures import CLASSIFY_SCHEMA

    context = unit_context(TEST_USER_ID)
    question = [HumanMessage("처리해 주세요.")]
    wire = []
    result = {"category": "other", "urgent": False}
    if purpose == "workflow_edit":
        result = {"kind": "question", "message": "제목은 무엇인가요?"}
    if purpose != "memory":
        tool = ai_edit.TOOL_NAME if purpose == "workflow_edit" else node_steps.OUTPUT_TOOL
        _tool_replies(monkeypatch, tool, result)

    def reply(request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(200, json=ANSWERS["openai"](json.dumps(result)))

    async def invoke():
        if purpose == "memory":
            recall = await system_model_call(context)
            content, incoming, outgoing = await recall("정리", "기억")
            return json.loads(content), incoming, outgoing
        if purpose == "workflow_node":
            step, _ = await node_steps.system_model(context)
            turn = await step(question, CLASSIFY_SCHEMA)
        else:
            edit, _ = await ai_edit.system_edit_model(context)
            turn = await edit(question)
        return turn.args, turn.tokens_in, turn.tokens_out

    with one_wire_for_both_paths(monkeypatch, reply):
        with monkeypatch.context() as disabled:
            disabled.setattr(
                settings,
                "llm_gateway_callers",
                ",".join(x for x in settings.llm_gateway_callers.split(",") if x != purpose),
            )
            assert gateway_enabled("followup")
            assert await invoke() == (result, 10, 4)
            assert await db.scalar(select(Attempt)) is None
            assert await db.scalar(select(SpendEvent)) is None
        assert await invoke() == (result, 10, 4)
    original, restored = wire
    assert original.url == restored.url
    assert json.loads(original.content) == json.loads(restored.content)
    [attempt] = (await db.scalars(select(Attempt))).all()
    [charge] = (await db.scalars(select(SpendEvent))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    assert (attempt.purpose, attempt.outcome) == (purpose, "success")
    assert hold.state == "settled" and hold.effect_id == attempt.effect_id
    assert (charge.model_id, charge.cost_usd) == (system_catalog.id, Decimal("0.07"))


@pytest.mark.parametrize("purpose", ["workflow_edit", "workflow_node", "memory", "room_router"])
async def test_the_scripted_model_answers_in_process(db, monkeypatch, purpose, system_catalog):
    from unittest.mock import AsyncMock

    from langchain_core.messages import HumanMessage
    from sqlalchemy import select

    from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
    from app.agent_runtime.model_provider_registry import PROVIDER_MAP
    from app.llm_gateway.credentials import gateway_enabled
    from app.models.execution_contract import Attempt
    from app.services.memory_consolidation import system_model_call
    from app.services.system_credential_resolver import ResolvedSystemModel
    from app.workflows import ai_edit, node_steps
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID
    from tests.workflow_fixtures import CLASSIFY_SCHEMA

    scripted = ResolvedSystemModel("e2e_scripted", "e2e-scripted", None, None)
    monkeypatch.setitem(PROVIDER_MAP, "e2e_scripted", E2EScriptedChatModel)
    monkeypatch.setattr(
        "app.services.system_credential_resolver.resolve_system_model",
        AsyncMock(return_value=scripted),
    )
    context = unit_context(TEST_USER_ID)
    question = [HumanMessage("처리해 주세요.")]
    if purpose == "memory":
        call = await system_model_call(context)
        assert (await call("정리", "기억"))[0]
    elif purpose == "workflow_node":
        call, _ = await node_steps.system_model(context)
        assert (await call(question, CLASSIFY_SCHEMA)).args
    elif purpose == "workflow_edit":
        call, _ = await ai_edit.system_edit_model(context)
        turn = await call(question)
        assert turn.args and turn.args["message"] == "어떤 자료를 다루는 흐름인가요?"
    else:
        assert not gateway_enabled(purpose, scripted.provider)
        return
    assert call.gateway_booked is False
    assert await db.scalar(select(Attempt)) is None
