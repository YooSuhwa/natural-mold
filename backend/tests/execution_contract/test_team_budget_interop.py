from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.authz.execution_access import Pins
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch
from app.hooks.base import ModelCharge
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import ChargeLink, CompanyCharge, Participant, Reservation
from app.models.organization import Tenant
from app.services.execution_contract.budget import Quote
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.research_search_policy import SearchPolicyError
from app.services.search_credentials import search_dispatch_scope, send_search
from app.skills.execution import skill_images as images
from app.team.delivery import confirm, dispatch, prepare
from app.team.messages import send
from tests.execution_contract.test_search_dispatch import setup
from tests.execution_contract.test_skill_images import Fixture
from tests.test_team_messages import members


@pytest.mark.parametrize("limit", ["0.069", "0.070"])
@pytest.mark.usefixtures("quoted_team_budget")
async def test_search_image_and_delegated_input_share_the_company_cap(db, monkeypatch, limit):
    subject, fence, _ = await setup(db, monkeypatch)
    run = await db.get_one(ConversationRun, fence.run_id)
    actor = (
        await db.scalars(select(Participant).filter_by(run_id=run.id, parent_path_id=None))
    ).one()
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.limits = {"monthly_spend_limit": limit}
    await db.commit()
    parent, child = await members(db, run, actor, fence, 1)
    msg = await send(db, child, "topic", "question", "진행할까요?", to=parent.task_id)
    await db.commit()
    pending = await prepare(db, parent, msg.id, Quote(Decimal(".02"), "model-v1", "fixture"))
    await db.commit()
    service = Fixture()
    price = images.Price(service, {"model": service.model, "prompt": "test"}, {}, "test")
    batch = await images.create_batch(db, fence, actor, [price], service.until)
    await db.commit()
    quote, _, ask = await images.bind_item(db, fence, actor, price, service.until, False)
    assert ask
    plan = SimpleNamespace(
        plan_id=None,
        plan={"quote": quote},
        request_id=actor.request_id,
        path_id=actor.path_id,
        plan_digest="b" * 64,
        call_id="image",
        state="approved",
    )
    await images.consent(db, plan)
    await db.commit()
    item, claim = await images.reserve_and_claim(db, fence, actor, plan, price, Pins(fence.tenant))
    await db.commit()
    assert claim.send
    assert sorted((await db.scalars(select(Reservation.max_amount))).all()) == [
        Decimal(".02"),
        Decimal(".04"),
    ]
    calls = []

    async def answer(req):
        calls.append(req.url.host)
        return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})

    async def search(key):
        with (
            run_fence_scope(fence),
            search_dispatch_scope(ToolDispatch(key, "lookup", "a" * 64, False)),
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                return await send_search(
                    subject, "tavily", {"query": "fixture", "search_depth": "basic"}, client
                )

    if limit == "0.069":
        with pytest.raises(SearchPolicyError):
            await search("too-early")
        assert not calls
    else:
        assert (await search("first"))["results"] == []
    receipt = images.Receipt("only", Decimal(".034"), datetime.now(UTC).date(), b"")
    for _ in range(2):
        await images.settle(db, item, claim.attempt_id, receipt)
        await db.commit()
    if not calls:
        assert (await search("first"))["results"] == []
    with pytest.raises(SearchPolicyError):
        await search("first")
    assert calls == ["api.tavily.com"]
    received = await dispatch(db, parent, msg.id)
    await db.commit()
    await confirm(db, parent, received, "checkpoint")
    await db.commit()
    event = Line.measured(ModelCharge(uuid4(), 5, 3, 0.017, None, datetime.now(UTC).date()))
    for _ in range(2):
        await reconcile(db, received.attempt_id, Evidence("charged", "team-event"), (event,))
        await db.commit()
    assert (await db.get_one(Reservation, pending.reservation_id)).actual_amount == Decimal(".017")
    assert sorted((await db.scalars(select(ChargeLink.amount))).all()) == [
        Decimal(".01"),
        Decimal(".017"),
        Decimal(".034"),
    ]
    assert (await db.scalars(select(CompanyCharge.amount_usd))).all() == [Decimal(".01")]
    assert batch.request_id == actor.request_id
