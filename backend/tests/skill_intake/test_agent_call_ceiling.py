import json
from decimal import Decimal

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from app.config import settings
from app.llm_gateway import adapters
from app.skills.intake import agent_transport
from app.skills.intake.agent_messages import request_body
from app.skills.intake.agent_transport import PreparationError, prepare_call
from tests.skill_intake.send_paths import unrecorded_guard
from tests.skill_intake.test_agent_caller import SLOT
from tests.skill_intake.test_agent_caller import job as job
from tests.skill_intake.test_agent_charges import ORIGIN, ROUTE

MESSAGES = [SystemMessage("규칙"), HumanMessage("문서에서 합계를 확인해 주세요.")]
GATEWAY = {**ROUTE, "provider": "openai_compatible", "base_url": ORIGIN + "/v1"}
CLAUDE = {**ROUTE, "provider": "anthropic", "base_url": "https://api.anthropic.com"}


@pytest.fixture(autouse=True)
def gateway_contract(monkeypatch):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.064512"))
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.2"))


def prepare(route, *, tools=(), limit=49152, messages=MESSAGES):
    return prepare_call(
        route=route, messages=messages, tools=tools, input_limit=limit, output_limit=2048
    )


def read_tool(**extra):
    return {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "파일을 읽습니다.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", **extra}},
            },
        },
    }


@pytest.mark.parametrize(("route", "tier"), [(ROUTE, "default"), (CLAUDE, "standard_only")])
def test_paid_requests_select_standard_processing_even_for_a_priority_account(route, tier):
    body = json.loads(prepare(route, tools=[read_tool()]).body)
    assert body["service_tier"] == tier
    assert not {"speed", "thinking", "reasoning_effort", "cache_control"}.intersection(body)


@pytest.mark.parametrize("route", [CLAUDE, {**GATEWAY, "unit_usd": "0.20000000"}])
def test_tool_system_prompt_is_reserved_even_for_a_single_function(route):
    tools = [read_tool()]
    body = request_body(route["provider"], route["model_name"], MESSAGES, tools, 2048)
    with pytest.raises(PreparationError, match="context_limit"):
        prepare(route, tools=tools, limit=len(body) + 674)
    assert prepare(route, tools=tools).body == body
    assert "tools" not in json.loads(prepare(route, limit=len(body) + 674).body)


@pytest.mark.parametrize("route", [ROUTE, {**GATEWAY, "unit_usd": "0.20000000"}])
def test_function_enum_expansion_counts_even_when_the_wire_request_fits(route):
    tools = [read_tool(enum=[f"item_{index}" for index in range(300)])]
    body = request_body(route["provider"], route["model_name"], MESSAGES, tools, 2048)
    with pytest.raises(PreparationError, match="context_limit"):
        prepare(route, tools=tools, limit=len(body) + 800)
    assert prepare(route, tools=tools).body == body


@pytest.mark.parametrize("route", [CLAUDE, {**GATEWAY, "unit_usd": "0.20000000"}])
def test_compatibility_characters_that_expand_during_tokenization(route):
    messages = [MESSAGES[0], HumanMessage("\ufdfa" * 1600)]
    with pytest.raises(PreparationError, match="context_limit"):
        prepare(route, messages=messages)


@pytest.mark.parametrize("route", [ROUTE, GATEWAY])
def test_small_context_cannot_hide_an_underfunded_whole_slot(route, monkeypatch):
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.1"))
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare({**route, "input_limit": 8192, "output_limit": 512, "unit_usd": "0.10000000"})


@pytest.mark.parametrize("amount", [None, Decimal("0.19"), Decimal("0.21"), Decimal("0.200000001")])
async def test_changed_inclusive_fee_ceiling_prevents_grant_and_http(monkeypatch, amount):
    route = {**GATEWAY, "unit_usd": "0.20000000"}
    pending = prepare(route)

    def unexpected(**_):
        pytest.fail("수수료 포함 상한이 바뀌었는데 HTTP 전송을 시작했습니다.")

    monkeypatch.setattr(adapters, "outbound_http_client", unexpected)
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", amount)
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare(route)
    with pytest.raises(PreparationError, match="evaluation_changed"):
        await pending.send(unrecorded_guard(route))


def test_grade_and_inherited_execution_fee_have_independent_contracts(monkeypatch):
    grade = {**GATEWAY, "purpose": "grade", "unit_usd": "0.06451200"}
    assert json.loads(prepare(grade).body)["max_tokens"] == 1024
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", None)
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare(GATEWAY)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.178176"))
    body = json.loads(prepare(GATEWAY).body)
    assert body["cache"]["no-cache"]
    assert body["disable_fallbacks"] and body["num_retries"] == 0
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare(grade)


@pytest.mark.parametrize(
    ("field", "replacement"),
    [("body", b'{"service_tier":"priority"}'), ("input_limit", 90000), ("output_limit", 5000)],
)
def test_approved_request_cannot_be_replaced_with_paid_options(field, replacement):
    request = prepare(ROUTE)
    with pytest.raises(AttributeError):
        setattr(request, field, replacement)


@pytest.mark.parametrize(
    ("route", "extra"),
    [
        (ROUTE, {"n": 2}),
        (ROUTE, {"service_tier": "priority"}),
        (ROUTE, {"max_completion_tokens": 4096}),
        (ROUTE, {"tools": [{"type": "web_search"}]}),
        (ROUTE, {"messages": [{"role": "user", "content": [{"type": "input_audio"}]}]}),
        (CLAUDE, {"thinking": {"type": "adaptive"}}),
        (CLAUDE, {"cache_control": {"type": "ephemeral"}}),
        (CLAUDE, {"tools": [{"type": "web_search", "name": "web_search"}]}),
        (
            CLAUDE,
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "과제", "cache_control": {"type": "ephemeral"}}
                        ],
                    }
                ]
            },
        ),
        ({**GATEWAY, "unit_usd": "0.20000000"}, {"num_retries": 1}),
        ({**GATEWAY, "unit_usd": "0.20000000"}, {"disable_fallbacks": False}),
    ],
)
def test_final_request_with_unquoted_options_is_rejected_before_grant(monkeypatch, route, extra):
    def unexpected_options(*args):
        body = json.loads(request_body(*args))
        return json.dumps(body | extra).encode()

    monkeypatch.setattr(agent_transport, "request_body", unexpected_options)
    with pytest.raises(PreparationError, match="invalid_tool_call"):
        prepare(route)


async def test_expanded_function_schema_never_reaches_a_reserved_slot(job):
    route = job.caller.plan["slot_routes"]["agent"]
    tools = [read_tool(enum=[f"item_{index}" for index in range(300)])]
    body = request_body(route["provider"], route["model_name"], MESSAGES, tools, 2048)
    reply = await job.caller.request(
        SLOT, messages=MESSAGES, tools=tools, input_limit=len(body) + 800, output_limit=2048
    )
    assert reply.reason_code == "context_limit"
    assert not job.grants and not job.sent


@pytest.mark.parametrize(
    ("route", "extra", "usage"),
    [
        (ROUTE, {}, {"prompt_tokens_details": {"cache_write_tokens": 4}}),
        (
            ROUTE,
            {},
            {"prompt_tokens_details": {"cache_write_tokens_details": {"ttl_30m_tokens": 4}}},
        ),
        (ROUTE, {}, {"prompt_tokens_details": {"audio_tokens": 4}}),
        (ROUTE, {}, {"prompt_tokens_details": {"image_tokens": 4}}),
        (ROUTE, {}, {"completion_tokens_details": {"audio_tokens": 4}}),
        (ROUTE, {"service_tier": "priority"}, {}),
        (CLAUDE, {}, {"cache_creation_input_tokens": 4}),
        (CLAUDE, {}, {"cache_creation": {"ephemeral_1h_input_tokens": 4}}),
        (CLAUDE, {}, {"service_tier": "priority"}),
        (CLAUDE, {}, {"server_tool_use": {"web_search_requests": 1}}),
    ],
)
async def test_unquoted_direct_charge_stays_pending_even_with_a_readable_answer(
    route, extra, usage, monkeypatch
):
    if route == CLAUDE:
        data = {
            "role": "assistant",
            "content": [{"type": "text", "text": "완료"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 2, **usage},
        }
    else:
        data = {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "완료"}}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, **usage},
        }

    def client(**_):
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=data | extra))
        return httpx.AsyncClient(transport=transport)

    monkeypatch.setattr(adapters, "outbound_http_client", client)
    reply = await prepare(route).send(unrecorded_guard(route))
    assert reply.reason_code == "provider_unknown"
    assert reply.cost_usd is None and reply.message is None
