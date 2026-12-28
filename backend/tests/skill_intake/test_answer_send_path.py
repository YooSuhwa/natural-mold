import json
from decimal import Decimal
from uuid import uuid5

import httpx
import pytest
from sqlalchemy import select, update

from app.authz.platform_scope import PlatformScope
from app.credentials.creation import CredentialCreation
from app.models.credential import Credential
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.model import Model
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.models.system_llm_setting import SystemLlmSetting
from app.services import system_credential_resolver
from app.services.execution_contract.identity import fingerprints
from app.skills.intake import paid
from app.skills.intake.evaluation_send import CALLER
from tests.authz.unit_scope_fixture import create_test_credential
from tests.skill_intake import test_answer_compatibility
from tests.skill_intake.send_paths import LocalGateway, purposes, send_through
from tests.skill_intake.test_answer_compatibility import prepare, reply, submit, use_provider
from tests.skill_intake.test_evaluation import _install_for_evaluation


async def quote(client, db, tmp_path, monkeypatch):
    return await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "질문"}], compare=False
    )


def signed_before_the_upgrade(path):
    """Older versions named the closed path in a quote, or wrote no path at all."""

    def sign(ctx, base):
        plan = base if path is None else {**base, "send_path": path}
        owner = [str(ctx.user_id), str(ctx.tenant_id), str(ctx.org_id)]
        return {**plan, "quote_id": next(iter(fingerprints([*owner, plan]).values()))}

    return sign


@pytest.mark.parametrize("path", ["legacy", None])
async def test_a_quote_for_the_closed_path_has_to_be_confirmed_again(
    client, db, tmp_path, monkeypatch, path
):
    with monkeypatch.context() as before:
        before.setattr(paid, "_signed", signed_before_the_upgrade(path))
        worker, url, consent = await quote(client, db, tmp_path, monkeypatch)
    refused = await client.post(url, json=consent)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "quote_changed")
    assert not await db.scalar(select(SkillEvaluationRun))
    options = {name: consent[name] for name in ("version", "repeats", "trigger_enabled")}
    options["baseline_comparison"] = consent["baseline_comparison"]
    fresh = await client.post(url.removesuffix("/runs") + "/estimate", json=options)
    assert fresh.status_code == 200, fresh.text
    renewed = {name: fresh.json()[name] for name in ("quote_id", "expires_at")}
    run = await submit(client, db, url, {**consent, **renewed})
    use_provider(monkeypatch, lambda *_: reply("답"))
    completed = await worker.run_once(db, run.id)
    assert completed and completed.status == "completed"
    assert await purposes(db) == {CALLER}


@pytest.mark.parametrize("damage", ["remove", "other", "legacy", None])
async def test_a_run_whose_path_changed_fails_before_its_reservation(
    client, db, tmp_path, monkeypatch, damage
):
    worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    plan = dict(run.run_config["quote"])
    assert plan.pop("send_path") == "llm_gateway"
    if damage != "remove":
        plan["send_path"] = damage
    run.run_config = {**run.run_config, "quote": plan}
    await db.commit()
    use_provider(monkeypatch, lambda *_: pytest.fail("damaged path reached the provider"))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert not await db.scalar(select(Attempt))


TRANSPORTS = ["direct", "agentgateway"]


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


def wire(monkeypatch, transport, model):
    """Put ``model`` where the provider is: behind agentgateway, or at the SDK's own socket."""
    if transport == "agentgateway":
        gateway = LocalGateway(monkeypatch, model)
        send_through(monkeypatch, gateway.handler)
        return gateway

    def handler(lib):
        async def send(request):
            answered = await model(request)
            headers, content = answered.headers.raw, answered.content
            return lib.Response(answered.status_code, headers=headers, content=content)

        return send

    send_through(monkeypatch, handler)
    return None


async def accepted(client, db, tmp_path, monkeypatch):
    worker, url, consent = await quote(client, db, tmp_path, monkeypatch)
    return worker, await submit(client, db, url, consent)


async def run_once(worker, db, run):
    finished = await worker.run_once(db, run.id)
    assert finished is not None
    return finished


async def only(db, table):
    [row] = await db.scalars(select(table).execution_options(populate_existing=True))
    return row


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("name", ["gpt-4o-mini", "claude-sonnet-4-6", "claude-sonnet-5-5"])
async def test_both_transports_send_the_same_request(
    client, db, tmp_path, monkeypatch, transport, name
):
    provider = "openai" if name.startswith("gpt") else "anthropic"
    for variable in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "ANTHROPIC_BASE_URL"):
        monkeypatch.setenv(variable, "https://unused.invalid/v1")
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
    gateway = wire(monkeypatch, transport, model)
    worker, run = await accepted(client, db, tmp_path, monkeypatch)
    if gateway:
        monkeypatch.setattr(
            system_credential_resolver,
            "open_values",
            lambda *_: pytest.fail("the worker opened the key"),
        )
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
    assert attempt.transport == transport


@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("end", ["complete", "cut_off", "unmeasured", "disconnected"])
async def test_a_known_charge_is_booked_once_and_an_unknown_one_stays_held(
    client, db, tmp_path, monkeypatch, transport, end
):
    sent = []

    async def model(request):
        sent.append(request)
        if end == "disconnected":
            raise httpx.ReadError("synthetic")
        if end == "unmeasured":
            return answer(request, usage=(None, None))
        return answer(request, finish="length" if end == "cut_off" else "stop")

    wire(monkeypatch, transport, model)
    worker, run = await accepted(client, db, tmp_path, monkeypatch)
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
    assert (attempt.tokens_in, attempt.tokens_out) == (20, 10)


@pytest.mark.parametrize("stopped", ["unreachable", "refused", "authorizer_down"])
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
            if stopped == "authorizer_down":
                gateway.authz = None
            else:
                await db.execute(update(Credential).values(status="revoked"))
                await db.commit()
            return await gateway.handler(lib)(request)

        return send

    worker, run = await accepted(client, db, tmp_path, monkeypatch)
    send_through(monkeypatch, handler)
    failed = await run_once(worker, db, run)
    assert (failed.status, failed.error_message) == ("failed", "evaluation_interrupted")
    assert gateway.verdicts == (["credential_unavailable"] if stopped == "refused" else [])
    attempt, hold = await only(db, Attempt), await only(db, Reservation)
    assert (attempt.outcome, attempt.token_used_at) == ("canceled", None)
    assert (hold.state, hold.actual_amount) == ("released", None)
    assert not await db.scalar(select(SpendEvent))
