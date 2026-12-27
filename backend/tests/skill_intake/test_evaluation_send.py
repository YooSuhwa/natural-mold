from dataclasses import replace
from pathlib import Path
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select

from app.authz.org_context import OrgContext
from app.config import settings
from app.exceptions import AppError
from app.marketplace.skill_runtime import SkillToolContext
from app.services.execution_contract.effects import Claim
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import evaluation_send

SLOT = "agent/2/0/with_skill/0"


class Gateway:
    def __init__(self):
        self.calls = []
        self.active = True

    def enabled(self, caller):
        return self.active and caller == "skill_eval_paid"

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return "gateway"


async def legacy():
    return "legacy"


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
        "send_path": evaluation_send.new_path(),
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


async def test_send_committed_grant_to_quoted_path_only(monkeypatch, db):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    context, grant, route = agent_call()
    plan = context.config["quote"]
    assert plan["send_path"] == "llm_gateway"
    gateway.active = False
    assert evaluation_send.new_path() == "legacy"
    payload = object()

    async def send(permission=grant):
        return await evaluation_send.dispatch(
            db, context, SLOT, permission, legacy=legacy, payload=payload, route=route
        )

    await db.execute(select(1))
    with pytest.raises(AppError):
        await send()
    await db.commit()
    with pytest.raises(AppError):
        await send(replace(grant, send=False))
    assert not gateway.calls
    assert await send() == "gateway"
    [accepted] = gateway.calls
    assert accepted["payload"] is payload
    assert accepted["limits"] == (1, 1)
    assert accepted["reserved"] == {
        "slot": SLOT,
        "job_id": context.run_id,
        "quote_id": plan["quote_id"],
        "attempt_id": grant.attempt_id,
    }
    assert accepted["reserved"]["quote_id"] != str(uuid5(context.run_id, SLOT))
    ctx = context.organization
    assert isinstance(ctx, OrgContext)
    assert accepted["spec"] == {
        "caller": "skill_eval_paid",
        "tenant_id": ctx.tenant_id,
        "org_id": ctx.org_id,
        "user_id": ctx.user_id,
        "run_id": None,
    }
    assert accepted["route"] == {
        "provider": "openai",
        "model_name": "tool-model",
        "base_url": "https://api.openai.com/v1",
        "transport": "direct",
    }


@pytest.mark.parametrize("path", ["legacy", "llm_gateway"])
@pytest.mark.parametrize(
    "change",
    ["provider", "model_name", "base_url", "transport", "purpose", "slot", "tenant", "path"],
)
async def test_route_or_scope_change_stops_both_senders(monkeypatch, db, path, change):
    gateway = Gateway()
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    context, grant, route = agent_call()
    plan = context.config["quote"]
    plan["send_path"] = path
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
        await evaluation_send.dispatch(
            db, context, SLOT, grant, legacy=legacy, route=route, payload=None
        )
    assert not gateway.calls


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai_compatible"])
async def test_route_must_respect_server_origin_even_if_both_values_match(
    db, monkeypatch, provider
):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", "https://example.invalid")
    context, grant, route = agent_call()
    route.update(provider=provider, base_url="https://other.invalid/v1")
    context.config["quote"]["slot_routes"]["agent"] = route
    await db.commit()
    with pytest.raises(AppError):
        await evaluation_send.dispatch(
            db, context, SLOT, grant, legacy=legacy, route=route, payload=None
        )


@pytest.mark.parametrize("path", [None, "legacy", "llm_gateway"])
async def test_answer_transition_never_rewrites_or_redirects_an_issued_quote(db, monkeypatch, path):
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
    gateway.active = path != "llm_gateway"
    await db.commit()
    result = await evaluation_send.dispatch(
        db, context, "answer/0/0/with_skill", grant, legacy=legacy, payload=[]
    )
    assert context.config["quote"] == plan
    assert result == ("gateway" if path == "llm_gateway" else "legacy")
    if path == "llm_gateway":
        [call] = gateway.calls
        assert call["route"]["base_url"] == "https://api.anthropic.com"
    else:
        assert not gateway.calls


async def test_missing_reserved_gateway_does_not_fall_back(db):
    context, grant, route = agent_call()
    context.config["quote"]["send_path"] = "llm_gateway"
    await db.commit()
    with pytest.raises(AppError):
        await evaluation_send.dispatch(
            db, context, SLOT, grant, legacy=legacy, route=route, payload=None
        )
