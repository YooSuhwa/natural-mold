from dataclasses import replace
from pathlib import Path
from uuid import uuid4, uuid5

import httpx
import pytest
from sqlalchemy import select

from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import AppError
from app.llm_authz.contract import REASON, UNAVAILABLE, UPSTREAM, VERDICT, Refusal
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, ReservedSend, Route
from app.llm_gateway.errors import AgentGatewayUnavailable
from app.llm_gateway.reserved import ReservedSendChanged, ReservedSendUsed
from app.marketplace.skill_runtime import SkillToolContext
from app.services.execution_contract.effects import Claim
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import evaluation_send

SLOT = "agent/2/0/with_skill/0"
KEY = evaluation_send.SavedKey(uuid4(), uuid4(), "synthetic")


class Gateway:
    def __init__(self):
        self.calls = []

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return "gateway"


async def call(guard):
    pytest.fail("the gateway stand-in never calls a model")


async def dispatch(db, context, slot, grant, **changes):
    options = {"seconds": 30, "call": call, "key": KEY, **changes}
    return await evaluation_send.dispatch(db, context, slot, grant, **options)


def agent_call():
    ctx = OrgContext(org_id=uuid4(), tenant_id=uuid4(), user_id=uuid4())
    route = {
        "provider": "openai",
        "model_name": "tool-model",
        "base_url": "https://api.openai.com/v1",
        "purpose": "agent",
        "transport": "direct",
    }
    plan = {
        "kind": "agent",
        "tenant": str(ctx.tenant_id),
        "quote_id": "consented-quote",
        "send_path": evaluation_send.SEND_PATH,
        "slot_routes": {"agent": route.copy()},
        "slots": [SLOT],
    }
    context = SkillEvaluationContext(
        run_id=uuid4(),
        skill_id=uuid4(),
        evaluation_set_id=uuid4(),
        skill_version=None,
        skill_content_hash=None,
        evals=[],
        runtime_context=SkillToolContext("trial", Path(), Path(), tenant_id=ctx.tenant_id),
        organization=ctx,
        config={"quote": plan},
    )
    return context, Claim(uuid4(), True, None), route


async def test_only_a_committed_grant_is_sent(monkeypatch, db):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    context, grant, route = agent_call()
    plan = context.config["quote"]

    async def send(permission=grant):
        return await dispatch(db, context, SLOT, permission, route=route)

    await db.execute(select(1))
    with pytest.raises(AppError):
        await send()
    await db.commit()
    with pytest.raises(AppError):
        await send(replace(grant, send=False))
    assert not gateway.calls
    assert await send() == "gateway"
    [accepted] = gateway.calls
    ctx = context.organization
    assert isinstance(ctx, OrgContext)
    assert plan["quote_id"] != str(uuid5(context.run_id, SLOT))
    assert accepted == {
        "spec": CallSpec("skill_eval_paid", ctx.tenant_id, ctx.org_id, ctx.user_id),
        "route": Route(
            "openai",
            "tool-model",
            "synthetic",
            base_url="https://api.openai.com/v1",
            model_id=KEY.model_id,
            credential_id=KEY.credential_id,
        ),
        "reserved": ReservedSend(context.run_id, SLOT, plan["quote_id"], grant.attempt_id),
        "limits": Limits(1, 1),
        "seconds": 30,
        "call": call,
    }


@pytest.mark.parametrize(
    "change",
    ["provider", "model_name", "base_url", "transport", "purpose", "slot", "tenant", "path"],
)
async def test_a_changed_route_or_scope_is_not_sent(monkeypatch, db, change):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    context, grant, route = agent_call()
    plan = context.config["quote"]
    if change in route:
        route[change] = "different"
    elif change == "tenant":
        plan["tenant"] = str(uuid4())
    elif change == "path":
        del plan["send_path"]
    else:
        plan["slots"] = ["agent/7/0/with_skill/0"]
    await db.commit()
    with pytest.raises(AppError):
        await dispatch(db, context, SLOT, grant, route=route)
    assert not gateway.calls


@pytest.mark.parametrize("kind", ["agent", "answer"])
@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai_compatible"])
async def test_route_must_respect_server_origin_even_if_both_values_match(
    db, monkeypatch, provider, kind
):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://example.invalid")
    context, grant, route = agent_call()
    plan = context.config["quote"]
    slot, options = SLOT, {"route": route}
    route.update(provider=provider, base_url="https://other.invalid/v1")
    plan["slot_routes"]["agent"] = route
    if kind == "answer":
        slot, options = "answer/0/0/with_skill", {}
        plan.update(kind=kind, provider=provider, model="answer-model", gateway=route["base_url"])
    await db.commit()
    with pytest.raises(AppError):
        await dispatch(db, context, slot, grant, **options)
    assert not gateway.calls


@pytest.mark.parametrize("path", ["llm_gateway", "legacy", None])
async def test_an_answer_is_sent_only_when_its_quote_names_this_path(db, monkeypatch, path):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    context, grant, _ = agent_call()
    assert isinstance(context.organization, OrgContext)
    plan = {
        "model": "answer-model",
        "provider": "anthropic",
        "tenant": str(context.organization.tenant_id),
        "quote_id": "preserved",
    }
    if path is not None:
        plan["send_path"] = path
    context.config["quote"] = plan.copy()
    await db.commit()
    if path == "llm_gateway":
        await dispatch(db, context, "answer/0/0/with_skill", grant)
        [sent] = gateway.calls
        assert sent["route"].base_url == "https://api.anthropic.com"
    else:
        with pytest.raises(AppError):
            await dispatch(db, context, "answer/0/0/with_skill", grant)
        assert not gateway.calls
    assert context.config["quote"] == plan


def refused(reason, **headers):
    request = httpx.Request("POST", "http://gateway.example.test")
    headers = {VERDICT: "denied", REASON: reason, **headers}
    response = httpx.Response(403, headers=headers, request=request)
    return httpx.HTTPStatusError("refused", request=request, response=response)


STOPPED = [(refused(reason), reason) for reason in Refusal if reason is not Refusal.TOKEN_USED]
DOWN = {VERDICT: "unavailable"}


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        *STOPPED,
        (AgentGatewayUnavailable(), "gateway_unreachable"),
        (refused(UNAVAILABLE, **DOWN), UNAVAILABLE),
        (refused(UNAVAILABLE, **DOWN, **{UPSTREAM: "1"}), None),
        (refused("", **DOWN), None),
        (refused("token_used"), None),
        (refused("something_new"), None),
        (refused("run_ended", **{UPSTREAM: "1"}), None),
        (httpx.ReadError("cut"), None),
        (TimeoutError(), None),
        (ReservedSendUsed(), None),
    ],
)
@pytest.mark.parametrize("transport", ["direct", "agentgateway"])
async def test_only_agentgateway_can_say_that_nothing_was_sent(
    monkeypatch, db, error, reason, transport
):
    class Failing(Gateway):
        async def send(self, **kwargs):
            route = kwargs["route"]
            carried = "" if transport == "agentgateway" else KEY.api_key
            assert (route.transport, route.api_key) == (transport, carried)
            raise error

    monkeypatch.setattr(settings, "llm_gateway_transport", transport)
    monkeypatch.setattr(evaluation_send, "gateway", Failing())
    context, grant, route = agent_call()
    await db.commit()
    known = transport == "agentgateway" and reason
    with pytest.raises(evaluation_send.NotSent if known else type(error)) as stopped:
        await dispatch(db, context, SLOT, grant, route=route)
    if known:
        assert stopped.value.reason == reason


async def test_a_changed_approval_is_known_to_be_unsent_on_either_transport(monkeypatch, db):
    class Changed(Gateway):
        async def send(self, **kwargs):
            raise ReservedSendChanged

    monkeypatch.setattr(evaluation_send, "gateway", Changed())
    context, grant, route = agent_call()
    await db.commit()
    with pytest.raises(evaluation_send.NotSent) as stopped:
        await dispatch(db, context, SLOT, grant, route=route)
    evidence = evaluation_send.unsent(SLOT, stopped.value.reason)
    assert (evidence.outcome, evidence.reason) == ("unsent", "reservation_changed")
    assert evidence.operator == evaluation_send.OPERATOR
