import asyncio
import gzip
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import AppError
from app.execution_digest import digest
from app.outbound.client import outbound_http_client
from app.skills.intake import agent_transport
from app.skills.intake.agent_transport import PreparationError, prepare_call
from tests.llm_contract.recordings import RECORDED

FOLDER = Path(__file__).parent / "handwritten" / "agent"
ORIGIN = "https://gateway.invalid"
URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "openai_compatible": f"{ORIGIN}/v1",
}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "파일을 읽습니다.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }
]
REQUEST = [SystemMessage("입력 파일을 확인하세요."), HumanMessage("첫 두 파일을 읽어 주세요.")]


@pytest.fixture(params=["openai", "anthropic", "litellm"])
def example(request):
    return json.loads((FOLDER / f"{request.param}.json").read_text())


@pytest.fixture(autouse=True)
def endpoint(monkeypatch):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.06451200"))
    monkeypatch.setattr(
        settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.178176")
    )


def model_route(fixture):
    return {
        "purpose": "agent",
        "role": "text_primary",
        "provider": fixture["provider"],
        "model_name": fixture["model"],
        "base_url": URLS[fixture["provider"]],
        "transport": "direct",
        "cost_per_input_token": "0.000003",
        "cost_per_output_token": "0.000015",
        "input_limit": 49152,
        "output_limit": 2048,
        "unit_usd": "0.17817600",
    }


def prepare(route, messages=REQUEST, tools=TOOLS, input_limit=49152, output_limit=2048):
    return prepare_call(
        route=route,
        messages=messages,
        tools=tools,
        input_limit=input_limit,
        output_limit=output_limit,
    )


def wire(monkeypatch, handler):
    def factory(**options):
        assert not options["environment_proxies"]
        assert not options["follow_redirects"]
        assert options["https_only"]
        assert options["ssrf_guard"]
        return outbound_http_client(transport=httpx.MockTransport(handler), **options)

    monkeypatch.setattr(agent_transport, "outbound_http_client", factory)


def headers(example, index=0):
    return example["headers"][index] if "headers" in example else {}


def final_turn(example):
    final = example["turns"][1]
    if example["provider"] == "anthropic":
        return final
    return final["choices"][0]["message"]


def tool_requests(example):
    tool_turn = example["turns"][0]
    if example["provider"] == "anthropic":
        return tool_turn["content"]
    return tool_turn["choices"][0]["message"]["tool_calls"]


def results():
    return [
        ToolMessage("파일 A", tool_call_id="call_a", name="read_file", artifact="not_sent"),
        ToolMessage("파일 B", tool_call_id="call_b", name="read_file", status="error"),
    ]


def check_billed(reply, example):
    assert reply.duration_ms >= 0
    assert reply.usage_metadata == {"input_tokens": 81, "output_tokens": 24}
    if example["provider"] == "openai_compatible":
        assert reply.receipt_ref == digest([f"{ORIGIN}/v1", "example_a"])
        assert reply.cost_usd == Decimal("0.00035674")
    else:
        assert reply.receipt_ref is None
        assert reply.cost_usd == Decimal("0.00060300")


async def test_replay_tool_turn_and_final_answer(monkeypatch, example):
    route = model_route(example)
    anthropic = route["provider"] == "anthropic"
    calls = iter(range(2))

    def answer(request):
        index = next(calls)
        assert request.method == "POST"
        assert request.url == URLS[route["provider"]] + (
            "/v1/messages" if anthropic else "/chat/completions"
        )
        assert b"not_sent" not in request.content
        body = json.loads(request.content)
        assert body["model"] == route["model_name"]
        assert body["stream"] is False
        for extra in ("thinking", "reasoning_effort", "cache_control", "fallbacks"):
            assert extra not in body
        if route["provider"] == "openai_compatible":
            assert "temperature" not in body
            assert body["cache"]["no-cache"]
            assert request.headers["cache-control"] == "no-cache, no-store"
            assert body["disable_fallbacks"]
            assert body["num_retries"] == 0
        else:
            assert body["temperature"] == 0
        assert (
            body["max_completion_tokens" if route["provider"] == "openai" else "max_tokens"] == 2048
        )
        messages = body["messages"]
        if anthropic:
            assert request.headers["x-api-key"] == "synthetic"
            assert request.headers["anthropic-version"] == "2023-06-01"
            assert body["system"] == REQUEST[0].content
            assert messages[0] == {"role": "user", "content": REQUEST[1].content}
            assert body["tools"][0]["input_schema"] == TOOLS[0]["function"]["parameters"]
            if index:
                assistant, user = messages[1:]
                assert assistant["role"] == "assistant" and user["role"] == "user"
                assert user["content"][1]["is_error"] is True
                for sent, returned, result in zip(
                    assistant["content"], user["content"], results(), strict=True
                ):
                    assert sent["id"] == returned["tool_use_id"] == result.tool_call_id
                    assert sent["type"] == "tool_use" and returned["type"] == "tool_result"
                    assert returned["content"] == result.content
                    assert sent["input"]["path"] == f"/inputs/{result.tool_call_id[-1]}.txt"
        else:
            assert request.headers["authorization"] == "Bearer synthetic"
            assert messages[0] == {"role": "system", "content": REQUEST[0].content}
            assert messages[1] == {"role": "user", "content": REQUEST[1].content}
            assert body["tools"][0] == TOOLS[0]
            if index:
                assert messages[2]["role"] == "assistant" and messages[2]["content"] is None
                for sent, returned, result in zip(
                    messages[2]["tool_calls"], messages[3:], results(), strict=True
                ):
                    assert sent["id"] == returned["tool_call_id"] == result.tool_call_id
                    assert returned["role"] == "tool" and returned["content"] == result.content
                    assert (
                        json.loads(sent["function"]["arguments"])["path"]
                        == f"/inputs/{result.tool_call_id[-1]}.txt"
                    )
        return httpx.Response(
            200,
            headers={**headers(example, index), "content-encoding": "gzip"},
            content=gzip.compress(json.dumps(example["turns"][index]).encode()),
        )

    wire(monkeypatch, answer)
    prepared = prepare(route)
    assert "파일" not in repr(prepared)
    prepared.route["model_name"] = "ignored"
    assert prepared.route == route
    first = await prepared.send(api_key="synthetic", timeout_seconds=30)
    check_billed(first, example)
    assert first.reason_code is None
    assert first.finish_reason == ("tool_use" if anthropic else "tool_calls")
    assert first.message is not None and first.message.content == ""
    for call, result in zip(first.message.tool_calls, results(), strict=True):
        assert call["id"] == result.tool_call_id
        assert call["name"] == result.name
        assert call["args"]["path"] == f"/inputs/{result.tool_call_id[-1]}.txt"
    with pytest.raises(PreparationError, match="already_sent"):
        await prepared.send(api_key="synthetic", timeout_seconds=30)
    follow_up = prepare(route, [*REQUEST, first.message, *results()])
    final = await follow_up.send(api_key="synthetic", timeout_seconds=30)
    assert final.reason_code is None
    assert final.finish_reason == ("end_turn" if anthropic else "stop")
    assert final.message is not None and final.message.content and not final.message.tool_calls
    assert "private reasoning" not in str(final.message.content)
    assert final.usage_metadata == {"input_tokens": 136, "output_tokens": 19}
    if route["provider"] == "openai_compatible":
        assert final.receipt_ref == digest([f"{ORIGIN}/v1", "example_b"])
        assert final.cost_usd == Decimal("0.00000000")
    else:
        assert final.cost_usd == Decimal("0.00069300")


@pytest.mark.parametrize(
    "issue", ["duplicate", "missing", "reversed", "absent", "trailing", "changed", "cut", "orphan"]
)
def test_reject_broken_history_before_authorization(example, issue):
    calls = [
        {"name": "read_file", "args": {"path": f"/inputs/{name}.txt"}, "id": f"call_{name}"}
        for name in ("a", "b")
    ]
    returned = results()
    if issue == "duplicate":
        calls[1]["id"] = "call_a"
    elif issue == "missing":
        returned.pop()
    elif issue == "reversed":
        returned.reverse()
    elif issue == "absent":
        calls[0]["id"] = ""
    elif issue == "trailing":
        returned.append(returned[-1])
    elif issue == "changed":
        returned[1].name = "another_tool"
    metadata = {"finish_reason": "length"} if issue == "cut" else {}
    assistant = AIMessage("", tool_calls=calls, response_metadata=metadata)
    history = [*REQUEST, assistant, *returned]
    if issue == "orphan":
        history.remove(assistant)
    with pytest.raises(PreparationError, match="invalid_tool_call"):
        prepare(model_route(example), history)


@pytest.mark.parametrize(
    "issue", ["truncated", "duplicate", "missing_id", "partial", "bad_args", "wrong_finish", "role"]
)
async def test_bad_tool_turn_is_charged_but_never_executed(monkeypatch, example, issue):
    body = example["turns"][0]
    first, second = tool_requests(example)
    anthropic = example["provider"] == "anthropic"
    if issue == "truncated":
        if anthropic:
            body["stop_reason"] = "max_tokens"
        else:
            body["choices"][0]["finish_reason"] = "length"
    elif issue == "duplicate":
        second["id"] = first["id"]
    elif issue == "missing_id":
        del second["id"]
    elif issue == "partial":
        body["incomplete_details"] = {"reason": "max_output_tokens"}
    elif issue == "bad_args":
        if anthropic:
            second["input"] = []
        else:
            second["function"]["arguments"] = '{"path": "first", "path": "second"}'
    elif issue == "wrong_finish":
        if anthropic:
            body["stop_reason"] = "end_turn"
        else:
            body["choices"][0]["finish_reason"] = "stop"
    elif anthropic:
        body["role"] = "user"
    else:
        body["choices"][0]["message"]["role"] = "user"
    wire(monkeypatch, lambda _: httpx.Response(200, json=body, headers=headers(example)))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    check_billed(reply, example)
    assert reply.message is None
    assert reply.reason_code == "invalid_tool_call"


async def test_recorded_gateway_cut_call_is_not_a_tool(monkeypatch):
    recorded = RECORDED["cut_tool_call"]
    route = model_route({"provider": "openai_compatible", "model": recorded["request"]["model"]})
    receipt = {"x-litellm-call-id": "recorded", "x-litellm-response-cost": "0.000355"}
    wire(monkeypatch, lambda _: httpx.Response(200, json=recorded["response"], headers=receipt))
    result = await prepare(route, tools=recorded["request"]["tools"]).send(
        api_key="synthetic", timeout_seconds=30
    )
    assert result.finish_reason == "length"
    assert result.message is None and result.reason_code == "invalid_tool_call"
    assert result.cost_usd == Decimal("0.00035500")


@pytest.mark.parametrize("issue", ["absent", "negative", "boolean", "missing_output", "overflow"])
async def test_no_cost_inferred_from_missing_or_broken_usage(monkeypatch, example, issue):
    body = example["turns"][0]
    key = "output_tokens" if example["provider"] == "anthropic" else "completion_tokens"
    if issue == "absent":
        del body["usage"]
    elif issue == "missing_output":
        del body["usage"][key]
    else:
        body["usage"][key] = {"negative": -1, "boolean": True, "overflow": 2**32}[issue]
    wire(monkeypatch, lambda _: httpx.Response(200, headers=headers(example), json=body))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    assert reply.reason_code == "provider_unknown"
    assert reply.message is None and reply.cost_usd is None and reply.receipt_ref is None


@pytest.mark.parametrize(
    "issue", ["missing", "conflicting", "negative", "invalid", "absent_id", "too_small"]
)
async def test_gateway_receipt_needs_verified_cost_and_id(monkeypatch, issue):
    example = json.loads((FOLDER / "litellm.json").read_text())
    data = headers(example)
    if issue == "absent_id":
        del data["x-litellm-call-id"]
    else:
        data["x-litellm-response-cost"] = {
            "missing": "",
            "conflicting": "0,0.5",
            "negative": "-1",
            "invalid": "NaN",
            "too_small": "1e-10",
        }[issue]
    wire(monkeypatch, lambda _: httpx.Response(200, headers=data, json=example["turns"][0]))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    assert reply.reason_code == "provider_unknown"
    assert reply.cost_usd is None and reply.message is None


@pytest.mark.parametrize("issue", ["empty", "tool", "cut", "normal"])
async def test_grader_can_only_return_an_uncut_final_answer(monkeypatch, example, issue):
    route = {
        **model_route(example),
        "purpose": "grade",
        "role": "text_fallback",
        "unit_usd": "0.06451200",
    }
    with pytest.raises(PreparationError, match="invalid_tool_call"):
        prepare(route)
    body = example["turns"][0 if issue == "tool" else 1]
    if issue == "empty":
        final_turn(example)["content"] = [] if route["provider"] == "anthropic" else " "
    if issue == "cut":
        if route["provider"] == "anthropic":
            body["stop_reason"] = "max_tokens"
        else:
            body["choices"][0]["finish_reason"] = "length"

    def answer(request):
        request_body = json.loads(request.content)
        assert "tools" not in request_body
        assert request_body.get("max_tokens", request_body.get("max_completion_tokens")) == 1024
        return httpx.Response(200, headers=headers(example), json=body)

    wire(monkeypatch, answer)
    reply = await prepare(route, tools=[]).send(api_key="synthetic", timeout_seconds=30)
    assert reply.cost_usd is not None
    if issue == "normal":
        assert reply.message is not None and reply.reason_code is None
    else:
        assert reply.message is None and reply.reason_code == "invalid_tool_call"


async def test_overage_keeps_measured_usage_and_stops(monkeypatch, example):
    route = model_route(example)
    route["output_limit"] = 11
    wire(
        monkeypatch,
        lambda _: httpx.Response(200, json=example["turns"][0], headers=headers(example)),
    )
    reply = await prepare(route).send(api_key="synthetic", timeout_seconds=30)
    check_billed(reply, example)
    assert reply.reason_code == "provider_over_limit" and reply.message is None


def test_validate_route_and_input_before_grant(example):
    route = model_route(example)
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare({**route, "base_url": "https://other.invalid/v1"})
    with pytest.raises(PreparationError, match="evaluation_changed"):
        prepare({**route, "unit_usd": "0.00000001"})
    with pytest.raises(PreparationError, match="context_limit"):
        prepare(route, messages=[REQUEST[0], HumanMessage("가" * 16384)])
    with pytest.raises(PreparationError, match="context_limit"):
        prepare(
            route,
            tools=[
                {
                    "type": "function",
                    "function": {**TOOLS[0]["function"], "description": "x" * 49152},
                }
            ],
        )
    with pytest.raises(PreparationError, match="context_limit"):
        prepare({**route, "input_limit": 512})
    with pytest.raises(PreparationError, match="invalid_tool_call"):
        prepare(route, tools=[{"type": "web_search"}])


@pytest.mark.parametrize("mode", ["redirect", "lost", "busy", "blocked", "cancelled"])
async def test_no_second_send_for_one_permission(monkeypatch, example, mode):
    sent = False

    def answer(request):
        nonlocal sent
        assert not sent, "A paid provider request must not be sent twice"
        sent = True
        if mode == "redirect":
            return httpx.Response(307, headers={"location": "https://other.invalid"})
        if mode == "busy":
            return httpx.Response(503)
        if mode == "blocked":
            return httpx.Response(403)
        if mode == "cancelled":
            raise asyncio.CancelledError
        raise httpx.ReadError("lost response")

    wire(monkeypatch, answer)
    prepared = prepare(model_route(example))
    if mode == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await prepared.send(api_key="synthetic", timeout_seconds=30)
    else:
        result = await prepared.send(api_key="synthetic", timeout_seconds=30)
        assert result.reason_code == (
            "provider_blocked" if mode == "blocked" else "provider_unknown"
        )
        assert result.message is None and result.cost_usd is None
    assert sent
    with pytest.raises(PreparationError, match="already_sent"):
        await prepared.send(api_key="synthetic", timeout_seconds=30)


@pytest.mark.parametrize("field", ["choices", "empty", "missing", "missing_reason", "refusal"])
async def test_unusable_payload_keeps_verified_charge(monkeypatch, example, field):
    body = example["turns"][0]
    anthropic = example["provider"] == "anthropic"
    if field == "refusal":
        if anthropic:
            body["stop_reason"] = "refusal"
        else:
            body["choices"][0]["message"]["refusal"] = "service declined"
    elif field == "missing_reason":
        if anthropic:
            del body["stop_reason"]
        else:
            del body["choices"][0]["finish_reason"]
    elif field == "missing":
        del body["content" if anthropic else "choices"]
    elif field == "empty":
        body["content" if anthropic else "choices"] = []
    elif anthropic:
        body["content"] = [None]
    else:
        body["choices"] *= 2
    wire(monkeypatch, lambda _: httpx.Response(200, json=body, headers=headers(example)))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    check_billed(reply, example)
    assert reply.message is None
    assert reply.reason_code == ("provider_blocked" if field == "refusal" else "invalid_tool_call")


async def test_distinguish_litellm_overcharge_from_missing_evidence(monkeypatch):
    example = json.loads((FOLDER / "litellm.json").read_text())
    values = {**headers(example), "x-litellm-response-cost": "0.17817601"}
    wire(monkeypatch, lambda _: httpx.Response(200, json=example["turns"][0], headers=values))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    assert reply.reason_code == "provider_over_limit"
    assert reply.cost_usd == Decimal("0.17817601")
    assert reply.receipt_ref == digest([f"{ORIGIN}/v1", "example_a"])
    assert reply.message is None


async def test_opaque_id_can_reappear_in_a_different_turn(monkeypatch, example):
    body = example["turns"][0]
    first, _ = tool_requests(example)
    first["id"] = "call_a!opaque=+"
    returned = results()
    returned[0].tool_call_id = first["id"]
    wire(monkeypatch, lambda _: httpx.Response(200, json=body, headers=headers(example)))
    route = model_route(example)
    reply = await prepare(route).send(api_key="synthetic", timeout_seconds=30)
    assert reply.message is not None
    assert reply.message.tool_calls[0]["id"] == first["id"]
    messages = [*REQUEST, reply.message, *returned, reply.message, *returned]
    request = prepare(route, messages)
    assert first["id"] in request.body.decode()


async def test_grant_cannot_use_a_different_litellm_origin(monkeypatch):
    example = json.loads((FOLDER / "litellm.json").read_text())
    prepared = prepare(model_route(example))
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://changed.invalid")
    with pytest.raises(AppError) as failed:
        await prepared.send(api_key="synthetic", timeout_seconds=30)
    assert failed.value.code == "pricing_unavailable"


@pytest.mark.parametrize("path", ["legacy", "llm_gateway"])
async def test_paid_request_stays_on_issued_path(monkeypatch, example, db, path):
    from app.llm_gateway.attempts import Limits
    from app.llm_gateway.contracts import CallSpec, NullLedger, ReservedSend, Route
    from app.llm_gateway.guard import GatewayGuard
    from app.skills.intake import evaluation_send
    from tests.skill_intake.test_evaluation_send import KEY, SLOT, agent_call

    source = model_route(example)
    prepared = prepare(source)
    context, grant, _ = agent_call()
    ctx = context.organization
    assert isinstance(ctx, OrgContext)
    plan = context.config["quote"]
    plan.update(send_path=path, slot_routes={"agent": source.copy()})
    accepted = []

    class ReservedAdapter:
        async def send(self, *, spec, route, reserved, limits, seconds, call):
            assert not db.in_transaction()
            assert spec == CallSpec("skill_eval_paid", ctx.tenant_id, ctx.org_id, ctx.user_id)
            assert limits == Limits(1, 1)
            assert reserved == ReservedSend(
                context.run_id, SLOT, plan["quote_id"], grant.attempt_id
            )
            assert route == Route(
                source["provider"],
                source["model_name"],
                "",
                base_url=source["base_url"],
                model_id=KEY.model_id,
                credential_id=KEY.credential_id,
            )
            accepted.append("llm_gateway")
            guard = GatewayGuard.of(spec, route, NullLedger(), limits=limits, seconds=seconds)
            return await call(guard)

    async def legacy():
        accepted.append("legacy")
        return await prepared.send(api_key="synthetic", timeout_seconds=30)

    wire(
        monkeypatch,
        lambda _: httpx.Response(200, headers=headers(example), json=example["turns"][0]),
    )
    monkeypatch.setattr(evaluation_send, "gateway", ReservedAdapter())
    await db.commit()
    result = await evaluation_send.dispatch(
        db,
        context,
        SLOT,
        grant,
        seconds=30,
        legacy=legacy,
        call=lambda guard: prepared.send_with(guard, api_key="synthetic", timeout_seconds=30),
        key=KEY,
        route=prepared.route,
    )
    check_billed(result, example)
    assert accepted == [path]
    assert result.message is not None and result.message.tool_calls


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("x-litellm-model-group", "unexpected"),
        ("x-litellm-attempted-fallbacks", "1"),
        ("x-litellm-attempted-retries", "1"),
        ("x-litellm-cache-key", "saved"),
        ("x-litellm-cache-hit", "true"),
    ],
)
async def test_gateway_substitution_stops_tools_without_losing_the_bill(monkeypatch, name, value):
    example = json.loads((FOLDER / "litellm.json").read_text())
    values = {**headers(example), name: value}
    wire(monkeypatch, lambda _: httpx.Response(200, json=example["turns"][0], headers=values))
    reply = await prepare(model_route(example)).send(api_key="synthetic", timeout_seconds=30)
    check_billed(reply, example)
    assert reply.reason_code == "provider_blocked"
    assert reply.message is None
