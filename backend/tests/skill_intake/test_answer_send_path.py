import json
from decimal import Decimal
from uuid import uuid5

import httpx
import httpx2
import pytest
from sqlalchemy import select, update

from app.agent_runtime import model_provider_builders
from app.agent_runtime.model_factory import clear_model_cache
from app.authz.platform_scope import PlatformScope
from app.credentials.creation import CredentialCreation
from app.models.credential import Credential
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.system_llm_setting import SystemLlmSetting
from app.skills.intake import evaluation_send, paid
from tests.authz.unit_scope_fixture import create_test_credential
from tests.skill_intake import test_answer_compatibility
from tests.skill_intake.send_paths import LocalGateway, quote_on, send_through
from tests.skill_intake.test_answer_compatibility import prepare, reply, submit, use_provider
from tests.skill_intake.test_evaluation import _install_for_evaluation


async def quote(client, db, tmp_path, monkeypatch):
    return await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "질문"}], compare=False
    )


@pytest.mark.parametrize("issued", ["legacy", "llm_gateway", None])
async def test_an_upgrade_affects_only_new_quotes(client, db, tmp_path, monkeypatch, issued):
    with monkeypatch.context() as before:
        quote_on(before, issued)
        worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    original = json.loads(json.dumps(run.run_config["quote"]))
    assert original.get("send_path") == issued
    assert ("send_path" in original) == (issued is not None)
    assert original["quote_id"] == consent["quote_id"]
    sent = []

    def callback(system, body):
        assert not db.in_transaction()
        sent.append(body["task"])
        return reply("답")

    use_provider(monkeypatch, callback)
    completed = await worker.run_once(db, run.id)
    assert completed and completed.status == "completed"
    assert completed.run_config and completed.run_config["quote"] == original
    assert completed.summary
    assert sent == ["질문"]
    [charge] = await db.scalars(select(ChargeLink))
    assert charge.amount == Decimal("0.000040")
    assert charge.event_id == uuid5(charge.attempt_id, "model")
    attempt = await db.get_one(Attempt, charge.attempt_id, populate_existing=True)
    assert attempt.purpose == ("skill_eval_paid" if issued == "llm_gateway" else None)


@pytest.mark.parametrize("bad_path", ["remove", "other", "llm_gateway", None])
async def test_path_damage_fails_before_reservation(client, db, tmp_path, monkeypatch, bad_path):
    quote_on(monkeypatch, "legacy")
    worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    plan = dict(run.run_config["quote"])
    assert plan.pop("send_path") == "legacy"
    if bad_path != "remove":
        plan["send_path"] = bad_path
    run.run_config = {**run.run_config, "quote": plan}
    await db.commit()
    use_provider(monkeypatch, lambda *_: pytest.fail("damaged path reached the provider"))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert not await db.scalar(select(Attempt))


async def test_missing_gateway_never_falls_back_after_consent(client, db, tmp_path, monkeypatch):
    worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    assert run.run_config["quote"]["send_path"] == "llm_gateway"
    monkeypatch.setattr(evaluation_send, "gateway", None)
    use_provider(monkeypatch, lambda *_: pytest.fail("switched to legacy after consent"))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert not await db.scalar(select(Attempt))


PATHS = ["legacy", "llm_gateway", "agentgateway"]


def answer(request, *, finish="stop", usage=(20, 10)):
    """A provider's reply. The usual one costs 0.000040 at the test prices."""
    body = json.loads(request.content)
    incoming, outgoing = usage
    if request.url.host == "api.anthropic.com":
        assert request.headers["x-api-key"] == "sk-test"
        content = {
            "id": "msg",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "답"}],
            "stop_reason": {"stop": "end_turn", "length": "max_tokens"}[finish],
            "stop_sequence": None,
            "usage": {"input_tokens": incoming, "output_tokens": outgoing},
        }
    else:
        assert request.url.host == "api.openai.com"
        assert request.headers["authorization"] == "Bearer sk-test"
        message = {"role": "assistant", "content": "답"}
        counts = {"prompt_tokens": incoming, "completion_tokens": outgoing, "total_tokens": 30}
        content = {
            "id": "chat",
            "object": "chat.completion",
            "created": 1,
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            **({} if incoming is None else {"usage": counts}),
        }
    return httpx.Response(200, json={"model": body["model"], **content})


def wire(monkeypatch, path, model):
    """Put ``model`` where the provider is: behind agentgateway, or at the SDK's own socket."""
    clear_model_cache()
    if path == "agentgateway":
        gateway = LocalGateway(monkeypatch, model)
        send_through(monkeypatch, gateway.handler)
        return gateway

    async def send(self, request, **_):
        reply = await model(request)
        return httpx2.Response(reply.status_code, content=reply.content, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(
        model_provider_builders,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    )
    return None


async def accepted(client, db, tmp_path, monkeypatch, path):
    quote_on(monkeypatch, "legacy" if path == "legacy" else "llm_gateway")
    worker, url, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, url, consent)
    assert run.run_config["quote"]["send_path"] == ("legacy" if path == "legacy" else "llm_gateway")
    return worker, run


async def run_once(worker, db, run):
    finished = await worker.run_once(db, run.id)
    assert finished is not None
    return finished


async def only(db, table):
    [row] = await db.scalars(select(table).execution_options(populate_existing=True))
    return row


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("name", ["gpt-4o-mini", "claude-sonnet-4-6", "claude-sonnet-5-5"])
async def test_every_path_sends_the_same_request(client, db, tmp_path, monkeypatch, path, name):
    provider = "openai" if name.startswith("gpt") else "anthropic"
    sent = []

    async def model(request):
        assert not db.in_transaction()
        sent.append(json.loads(request.content))
        return answer(request)

    async def install(*args):
        skill = await _install_for_evaluation(*args)
        credential = await create_test_credential(
            db,
            CredentialCreation(
                definition_key=provider, name="evaluation", data={"api_key": "sk-test"}
            ),
            PlatformScope(),
        )
        choice = {"model_name": name, "credential_id": credential.id}
        await db.execute(update(SystemLlmSetting).values(choice))
        await db.execute(update(Model).values(provider=provider, model_name=name))
        return skill

    monkeypatch.setattr(test_answer_compatibility, "_install_for_evaluation", install)
    gateway = wire(monkeypatch, path, model)
    worker, run = await accepted(client, db, tmp_path, monkeypatch, path)
    if gateway:
        monkeypatch.setattr(paid, "provider", lambda *_: pytest.fail("the worker opened the key"))
    completed = await run_once(worker, db, run)
    assert completed.status == "completed", completed.error_message
    [body] = sent
    system = "Answer the task. No tools or external actions."
    limit = "max_completion_tokens" if provider == "openai" else "max_tokens"
    assert (body["model"], body[limit]) == (name, paid.OUTPUT_LIMIT)
    assert body.get("temperature") == (None if name == "claude-sonnet-5-5" else 0)
    if provider == "openai":
        assert body["messages"][0] == {"role": "system", "content": system}
    else:
        assert body["system"] == system
    assert json.loads(body["messages"][-1]["content"])["task"] == "질문"
    extra = {"stream"} if provider == "openai" else {"system"}
    assert body.keys() - {"temperature"} == {"model", "messages", limit} | extra
    attempt = await only(db, Attempt)
    assert gateway is None or gateway.verdicts == ["allowed"]
    assert (
        attempt.transport
        == {
            "legacy": None,
            "llm_gateway": "direct",
            "agentgateway": "agentgateway",
        }[path]
    )


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("end", ["complete", "cut_off", "unmeasured", "disconnected"])
async def test_a_known_charge_is_booked_once_and_an_unknown_one_stays_held(
    client, db, tmp_path, monkeypatch, path, end
):
    sent = []

    async def model(request):
        sent.append(request)
        if end == "disconnected":
            raise httpx.ReadError("synthetic")
        if end == "unmeasured":
            return answer(request, usage=(None, None))
        return answer(request, finish="length" if end == "cut_off" else "stop")

    wire(monkeypatch, path, model)
    worker, run = await accepted(client, db, tmp_path, monkeypatch, path)
    finished = await run_once(worker, db, run)
    assert finished.status == ("completed" if end == "complete" else "failed")
    finished.status = "queued"
    await db.commit()
    await worker.run_once(db, run.id)
    assert len(sent) == 1
    attempt, hold = await only(db, Attempt), await only(db, Reservation)
    if end in ("unmeasured", "disconnected"):
        assert (hold.state, hold.actual_amount, attempt.outcome) == ("unknown", None, "unknown")
        assert not await db.scalar(select(ChargeLink))
        assert not await db.scalar(select(SpendEvent))
        return
    cost = Decimal("0.000040")
    assert (hold.state, hold.actual_amount, attempt.outcome) == ("settled", cost, "completed")
    link, spend = await only(db, ChargeLink), await only(db, SpendEvent)
    assert link.event_id == spend.event_id == uuid5(attempt.attempt_id, "model")
    assert (link.amount, spend.cost_usd) == (cost, cost)
    assert (spend.purpose, attempt.lost_amount) == (attempt.purpose, None)
    if path != "legacy":
        assert (attempt.tokens_in, attempt.tokens_out) == (20, 10)


@pytest.mark.parametrize("stopped", ["unreachable", "refused"])
async def test_an_answer_that_never_left_gives_its_hold_back(
    client, db, tmp_path, monkeypatch, stopped
):
    async def model(request):
        pytest.fail("the request reached the provider")

    gateway = wire(monkeypatch, "agentgateway", model)
    assert gateway is not None

    def handler(lib):
        async def send(request):
            if stopped == "unreachable":
                raise lib.ConnectError("synthetic", request=request)
            await db.execute(update(Credential).values(status="revoked"))
            await db.commit()
            return await gateway.handler(lib)(request)

        return send

    worker, run = await accepted(client, db, tmp_path, monkeypatch, "agentgateway")
    send_through(monkeypatch, handler)
    failed = await run_once(worker, db, run)
    assert (failed.status, failed.error_message) == ("failed", "evaluation_interrupted")
    assert gateway.verdicts == ([] if stopped == "unreachable" else ["credential_unavailable"])
    attempt, hold = await only(db, Attempt), await only(db, Reservation)
    assert (attempt.outcome, attempt.token_used_at) == ("canceled", None)
    assert (hold.state, hold.actual_amount) == ("released", None)
    assert not await db.scalar(select(SpendEvent))
