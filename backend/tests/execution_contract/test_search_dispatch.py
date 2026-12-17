import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch
from app.config import settings
from app.credentials.tenant_encryption import seal
from app.models.credential import Credential
from app.models.execution_contract import CompanyCharge, Effect, Reservation
from app.models.organization import Tenant
from app.models.research_dispatch import ResearchAttempt
from app.models.tool_request_plan import ToolRequestPlan
from app.services.research_search_policy import SearchPolicyError
from app.services.search_credentials import search_dispatch_scope, send_search
from app.tenancy.limit_usage import Subject
from tests.execution_contract.test_chat import CTX
from tests.execution_contract.test_tool_plans import start
from tests.integration._seed import seed_conversation_with_agent
from tests.test_research_search_policy import attempt_count, set_policy


async def setup(db, monkeypatch):
    monkeypatch.setattr(settings, "research_company_keys", True)
    monkeypatch.setattr(settings, "research_tavily_enabled", True)
    monkeypatch.setenv("TAVILY_API_KEY", "never-this-key")
    await seed_conversation_with_agent()
    subject = Subject(CTX.tenant_id, CTX.org_id, CTX.user_id)
    tenant = await db.get_one(Tenant, subject.tenant_id)
    key = Credential(
        id=uuid4(),
        tenant_id=tenant.id,
        scope="tenant",
        definition_key="tavily",
        is_system=True,
        name="test",
        status="active",
        allowed_hosts=["api.tavily.com"],
    )
    await seal(key, {"api_key": "synthetic"}, db=db)
    db.add(key)
    tenant.settings = {
        **tenant.settings,
        "credential_orgs": {str(key.id): [str(subject.org_id)]},
        "search_credentials": {
            "tavily": {
                "credential_id": str(key.id),
                "mode": "bound",
                "unit_price": {"amount": "0.01", "currency": "USD"},
            }
        },
    }
    await set_policy(db, subject)
    _, run, fence = await start(db)
    assert fence.company_search
    return replace(subject, agent_id=run.agent_id), fence, key


@pytest.mark.parametrize(
    "outcome",
    [
        "ok",
        "discount",
        "missing_usage",
        "invalid_usage",
        "overrun",
        "unrelated",
        "lost",
        "revoked",
        "selected_key_revoked",
        "changed",
        "stop",
        "company_stop",
        "wrong_org",
        "no_dispatch",
        "missing_plan",
        "observe",
        "off",
        "emergency",
    ],
)
async def test_dispatch_once(db, monkeypatch, outcome):
    actor, fence, key = await setup(db, monkeypatch)
    if outcome == "changed":
        await seal(key, {"api_key": "new"}, db=db)
    elif outcome == "selected_key_revoked":
        tenant = await db.get_one(Tenant, actor.tenant_id)
        spare = Credential(
            id=uuid4(),
            tenant_id=tenant.id,
            scope="tenant",
            definition_key="tavily",
            is_system=True,
            name="spare",
            status="active",
            allowed_hosts=["api.tavily.com"],
        )
        await seal(spare, {"api_key": "unused"}, db=db)
        db.add(spare)
        tenant.settings = {
            **tenant.settings,
            "credential_orgs": {
                **tenant.settings["credential_orgs"],
                str(spare.id): [str(actor.org_id)],
            },
        }
        key.status = "revoked"
    elif outcome == "revoked":
        tenant = await db.get_one(Tenant, actor.tenant_id)
        tenant.settings = {**tenant.settings, "credential_orgs": {}}
    elif outcome == "unrelated":
        tenant = await db.get_one(Tenant, actor.tenant_id)
        tenant.settings = {**tenant.settings, "unrelated": True}
    elif outcome == "stop":
        monkeypatch.setattr(settings, "research_tavily_enabled", False)
    elif outcome == "company_stop":
        monkeypatch.setattr(settings, "research_company_keys", False)
    elif outcome in ("observe", "off"):
        monkeypatch.setattr(settings, "execution_contract_mode", outcome)
    elif outcome == "emergency":
        monkeypatch.setattr(settings, "execution_contract_stopped", True)
    elif outcome == "missing_plan":
        await db.delete((await db.scalars(select(ToolRequestPlan))).one())
    elif outcome == "wrong_org":
        actor = replace(actor, org_id=uuid4())
    elif outcome == "no_dispatch":
        fence = replace(fence, company_search=False)
    await db.commit()
    calls = []

    async def request(req):
        calls.append(req.url.host)
        assert json.loads(req.content).get("include_usage") is True
        assert req.headers["authorization"] == "Bearer synthetic"
        if outcome == "lost":
            raise httpx.ReadTimeout("lost")
        if outcome == "missing_usage":
            return httpx.Response(200, json={"results": []})
        credits = {"invalid_usage": True, "overrun": 3}.get(outcome, 1)
        return httpx.Response(200, json={"results": [], "usage": {"credits": credits}})

    with (
        run_fence_scope(fence),
        search_dispatch_scope(ToolDispatch("call", "lookup", "a" * 64, False)),
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
            for i in range(2):

                async def send():
                    return await send_search(
                        actor,
                        "tavily",
                        {
                            "query": "fixture",
                            "search_depth": "advanced" if outcome == "discount" else "basic",
                        },
                        client,
                    )

                if i == 0 and outcome in ("ok", "unrelated", "discount"):
                    assert (await send())["results"] == []
                else:
                    with pytest.raises(SearchPolicyError):
                        await send()
    sends = int(
        outcome
        in ("ok", "lost", "unrelated", "discount", "missing_usage", "invalid_usage", "overrun")
    )
    assert calls == ["api.tavily.com"] * sends
    assert await attempt_count(db) == sends
    assert len((await db.scalars(select(ResearchAttempt))).all()) == sends
    assert (await db.scalars(select(CompanyCharge.amount_usd))).all() == (
        [Decimal("0.01")] if outcome in ("ok", "unrelated", "discount") else []
    )
    if not sends:
        assert not (await db.scalars(select(Reservation))).all()
        assert not (await db.scalars(select(Effect))).all()
    if outcome == "discount":
        assert await db.scalar(select(ResearchAttempt.credits)) == 1
    if outcome in ("lost", "missing_usage", "invalid_usage", "overrun"):
        assert await db.scalar(select(Reservation.state)) == "unknown"
        assert await db.scalar(select(Effect.state)) == "unknown"
