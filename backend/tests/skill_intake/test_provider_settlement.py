"""Evaluation transport and billing contracts. All ordinary runs stay offline."""

import json
from decimal import Decimal

import httpx
import pytest

from app.config import settings
from app.exceptions import AppError
from app.services import system_credential_resolver as resolver
from app.skills.intake import evaluation_gateway as gateway
from app.skills.intake import paid
from app.skills.intake.evaluation import CRITERIA
from tests.skill_intake.gateway_worker import check_worker, register_gateway
from tests.skill_intake.send_paths import paths_taken
from tests.skill_intake.send_paths import send_path as send_path
from tests.skill_intake.test_evaluation import ANSWERS, _install_for_evaluation, assert_paid_answer


@pytest.mark.parametrize(
    ("provider", "url"),
    [("openai", "https://api.openai.com/v1"), ("anthropic", "https://api.anthropic.com")],
)
async def test_evaluation_sdk_has_one_send_and_pinned_endpoint(monkeypatch, provider, url):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unused.invalid/v1")
    monkeypatch.setenv("OPENAI_API_BASE", "https://unused.invalid/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://unused.invalid")
    model = "gpt-4o-mini" if provider == "openai" else "claude-test"

    async def resolve(*args, **kw):
        return resolver.ResolvedSystemModel(provider, model, "test-only", None)

    monkeypatch.setattr(resolver, "resolve_system_model", resolve)
    llm = await paid.provider(
        None,
        {
            "model": model,
            "provider": provider,
            "options": {"grader_model_id": "text_primary"},
            "tenant": "00000000-0000-0000-0000-000000000001",
        },
    )
    sdk = getattr(llm, "root_async_client" if provider == "openai" else "_async_client")
    assert sdk.max_retries == 0
    assert str(sdk.base_url).rstrip("/") == url


def response(
    *,
    call="unique",
    fee="0.00016214999999999998",
    incoming=7,
    outgoing=2,
    text: object = "3",
    finish="stop",
):
    return httpx.Response(
        200,
        headers={"x-litellm-call-id": call, "x-litellm-response-cost": fee},
        json={
            "id": "same-body",
            "usage": {"prompt_tokens": incoming, "completion_tokens": outgoing},
            "choices": [{"finish_reason": finish, "message": {"content": text}}],
        },
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"call": ""},
        {"call": "id, id"},
        {"fee": ""},
        {"fee": "0, 0"},
        {"fee": "-1"},
        {"fee": "NaN"},
        {"fee": "Infinity"},
        {"fee": "1_2"},
        {"fee": "1e-10"},
        {"fee": "1e12"},
        {"incoming": True},
        {"outgoing": -1},
        {"incoming": 2**32},
    ],
)
def test_no_unverified_fee(bad):
    with pytest.raises(AppError):
        gateway.read_receipt(response(**bad))


def test_distinct_charges_for_reused_completion_id():
    a = gateway.read_receipt(response())
    b = gateway.read_receipt(response(call="another", fee="0", text=None))
    assert a.reference("url") != b.reference("url")
    assert a.charged == Decimal("0.00016215")
    assert b.content is None and b.charged == 0


def test_only_exact_configured_https_origin(monkeypatch):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://example.invalid")
    for url in [
        None,
        "https://example.invalid/v1/extra",
        "http://example.invalid/v1",
        "https://example.invalid@other.invalid/v1",
        "https://other.invalid/v1",
    ]:
        with pytest.raises(AppError):
            gateway.endpoint(url)
    assert "private" not in repr(gateway.Gateway("url", "private", "model", 5))


@pytest.mark.parametrize(
    ("model", "temperature"), [("claude-sonnet-5-5", None), ("claude-sonnet-4-6", 0)]
)
async def test_an_evaluation_sends_a_temperature_only_to_a_model_that_takes_it(
    monkeypatch, model, temperature
):
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return response()

    wire = httpx.MockTransport(answer)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://example.invalid")
    monkeypatch.setattr(
        gateway, "outbound_http_client", lambda **_: httpx.AsyncClient(transport=wire)
    )
    llm = gateway.Gateway("https://example.invalid/v1", "test-only", model, 5)
    await llm.ainvoke([("system", "rules"), ("user", "question")])

    [body] = sent
    assert body["model"] == model
    assert body.get("temperature") == temperature


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize(
    "scenario",
    [
        "config",
        "normal",
        "queued_cancel",
        "inflight_cancel",
        "lost_worker",
        "missing",
        "unavailable",
        "invalid_answer",
        "format_retry",
        "free",
        "overage",
        "same_call",
    ],
)
async def test_worker_receipts(client, db, tmp_path, monkeypatch, scenario, send_path):
    origin = "https://gateway.invalid"
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", origin)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.00330"))
    sends = []

    def reply(request):
        assert request.url == origin + "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer synthetic"
        sends.append(request.url)
        grade = json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1})
        if scenario == "unavailable":
            return httpx.Response(503)
        text = grade if len(sends) % 2 == 0 else "3"
        if scenario == "invalid_answer":
            text = None
        elif scenario == "format_retry":
            text = {1: "3", 2: "not json", 3: grade}[len(sends)]
        return response(
            call="same" if scenario == "same_call" else str(len(sends)),
            fee={"free": "0", "missing": "", "overage": "0.004"}.get(scenario, "0.00015"),
            text=text,
        )

    def client_factory(**kw):
        assert (
            kw["ssrf_guard"]
            and kw["https_only"]
            and not kw["follow_redirects"]
            and not kw["environment_proxies"]
        )
        return httpx.AsyncClient(transport=httpx.MockTransport(reply))

    monkeypatch.setattr(gateway, "outbound_http_client", client_factory)
    await check_worker(client, db, tmp_path, monkeypatch, scenario, origin, "synthetic")
    assert len(sends) == {
        "format_retry": 3,
        "free": 2,
        "normal": 4,
        "config": 0,
        "queued_cancel": 0,
        "same_call": 2,
    }.get(scenario, 1)
    expected = {send_path} if sends else set()
    if scenario == "normal":
        expected.add("llm_gateway")
    assert await paths_taken(db) == expected


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-sonnet-4-6"])
@pytest.mark.parametrize(("content", "metadata", "answer"), ANSWERS)
async def test_gateway_settles_blocks_and_empty_answers(
    client, db, tmp_path, monkeypatch, content, metadata, answer, model, send_path
):
    from sqlalchemy import update

    from app.models.model import Model
    from app.models.system_llm_setting import SystemLlmSetting

    origin = "https://gateway.invalid"
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", origin)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.00330"))
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await register_gateway(db, origin, "synthetic")
    for table in (SystemLlmSetting, Model):
        await db.execute(
            update(table).where(table.model_name == "gpt-4o-mini").values(model_name=model)
        )
    await db.commit()
    sent = []

    def reply(request):
        body = json.loads(request.content)
        if model == "claude-sonnet-5-5":
            assert "temperature" not in body
        else:
            assert body["temperature"] == 0
        assert body["model"] == model
        sent.append([(m["role"], m["content"]) for m in body["messages"]])
        if len(sent) == 1:
            return response(
                call="answer",
                incoming=10,
                text=content,
                finish=metadata.get("finish_reason", "stop"),
            )
        grade = json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1})
        return response(call="grade", incoming=10, text=[{"type": "text", "text": grade}])

    monkeypatch.setattr(
        gateway,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(reply)),
    )
    await assert_paid_answer(client, db, skill, monkeypatch, sent, answer, Decimal("0.00016215"))
    assert await paths_taken(db) == {send_path}


@pytest.mark.parametrize("kind", ["refusal", "tool_use", "tool_call", "function_call"])
def test_interruption_blocks_override_apparently_complete_text(kind):
    content = [{"type": "text", "text": "partial"}, {"type": kind, "id": "pending"}]
    assert gateway.answer_text(content) is None
    receipt = gateway.read_receipt(response(text=content))
    assert receipt.content is None
    assert receipt.charged == Decimal("0.00016215")


@pytest.mark.parametrize("field", ["refusal", "tool_calls", "invalid_tool_calls", "function_call"])
def test_interrupted_gateway_reply_preserves_the_exact_charge_but_not_the_grade(field):
    raw = response(text='{"goal_met":')
    body = raw.json()
    body["choices"][0]["message"][field] = "declined" if field == "refusal" else [{"id": "call"}]
    receipt = gateway.read_receipt(httpx.Response(200, headers=raw.headers, json=body))
    assert receipt.content is None
    assert receipt.call_id == "unique"
    assert receipt.charged == Decimal("0.00016215")


def test_gateway_requires_chat_completion_stop_even_for_anthropic_models():
    receipt = gateway.read_receipt(response(text="partial", finish="end_turn"))
    assert receipt.content is None
    assert receipt.charged == Decimal("0.00016215")


@pytest.mark.parametrize("count", [None, 0, 2])
def test_missing_or_ambiguous_choices_preserve_the_charge_only(count):
    raw = response()
    body = raw.json()
    if count is None:
        del body["choices"]
    else:
        body["choices"] *= count
    receipt = gateway.read_receipt(httpx.Response(200, headers=raw.headers, json=body))
    assert receipt.content is None
    assert receipt.call_id == "unique"
    assert receipt.usage_metadata == {"input_tokens": 7, "output_tokens": 2}
    assert receipt.charged == Decimal("0.00016215")
