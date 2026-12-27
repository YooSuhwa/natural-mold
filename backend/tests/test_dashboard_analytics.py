import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_metrics import ConversationRunMetrics
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from tests.authz.agent_route_fixture import ME, OTHER_USER_ID, authz_override, enforce, seed_agent
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID

pytestmark = pytest.mark.asyncio
contract = json.loads(
    (
        Path(__file__).parents[2] / "docs/contracts/dashboard-1a/dashboard-1a-contract.json"
    ).read_text()
)
BASE = "/api/analytics/v1"
SCOPE = {"org_id": TEST_ORG_ID, "tenant_id": TEST_TENANT_ID}


async def record(
    db,
    agent,
    *,
    user=TEST_USER_ID,
    status="completed",
    source="ui",
    when=None,
    tokens=None,
    cost=None,
    linked=False,
    elapsed=None,
    ttft=None,
    code="PRIVATE",
):
    now = datetime.now(UTC)
    conversation = Conversation(
        id=uuid4(),
        agent_id=agent,
        source=source,
        user_id=user,
        agent_name_snapshot="PRIVATE",
        last_activity_at=now,
        **SCOPE,
    )
    run = ConversationRun(
        id=uuid4(),
        agent_id=agent,
        conversation_id=conversation.id,
        user_id=user,
        started_at=None if status == "queued" else when or now.replace(tzinfo=None),
        source="chat",
        status=status,
        run_source="CHAT",
        invoker_type="user",
        input_preview="PRIVATE",
        error_code=code,
        error_message="PRIVATE",
        **SCOPE,
    )
    db.add_all(
        [conversation, run, ConversationRunMetrics(run_id=run.id, elapsed_ms=elapsed, ttft_ms=ttft)]
    )
    if tokens is not None:
        usage = TokenUsage(
            id=uuid4(),
            agent_id=agent,
            caller_user_id=user,
            conversation_id=conversation.id,
            run_id=run.id,
            model_name="PRIVATE",
            prompt_tokens=tokens,
            completion_tokens=0,
            total_tokens=tokens,
            estimated_cost=cost,
            **SCOPE,
        )
        db.add(usage)
        if linked:
            db.add(
                SpendEvent(
                    event_id=uuid4(),
                    usage_id=usage.id,
                    agent_id=agent,
                    user_id=user,
                    spent_on=now.date(),
                    settled_at=now,
                    cost_usd=cost,
                    tokens_in=tokens,
                    tokens_out=0,
                    **SCOPE,
                )
            )
    await db.flush()
    return run


async def test_d02_projection(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    case = contract["projection_example"]
    for row in case["input_runs"]:
        run = await record(
            db,
            agent,
            status=row["status"],
            elapsed=row["elapsed_ms"],
            ttft=row["ttft_ms"],
            tokens=1 if row["cost_usd"] else None,
            cost=row["cost_usd"],
            linked=True,
        )
        if row["id"] in case["pending_approval_run_ids"]:
            for key in ("a", "b"):
                db.add(
                    ApprovalRequest(
                        run_id=run.id,
                        conversation_id=run.conversation_id,
                        source="chat",
                        interrupt_id=key,
                        subject_user_id=TEST_USER_ID,
                        decider_user_id=TEST_USER_ID,
                        args_digest="x" * 64,
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                        **SCOPE,
                    )
                )
    await db.commit()
    path = f"{BASE}/agents/{agent}"
    resp = await client.get(path + "/performance?scope=agent&period=7d")
    assert resp.status_code == 200, resp.text
    found = resp.json()
    expected = case["response"]
    for key in (
        "schema_version",
        "coverage",
        "metric_version",
        "started",
        "outcomes",
        "pending_approval_within_interrupted",
        "success",
        "latency_ms",
        "ttft_ms",
        "next_cursor",
    ):
        assert found[key] == expected[key]
    assert Decimal(found["settled"]["amount"]) == Decimal("0.07")
    assert found["settled"]["sample_count"] == 3
    assert "PRIVATE" not in resp.text
    details = await client.get(path + "/runs?scope=self&status=failed&error_code=other")
    assert len(details.json()["items"]) == 1 and "PRIVATE" not in details.text


async def test_an_answer_cut_at_the_output_limit_has_its_own_reason(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    await record(
        db, agent, status="failed", code=run_error_code(OutputLimitError(), "stream_error")
    )
    await db.commit()
    path = f"{BASE}/agents/{agent}/runs?scope=self&status=failed&error_code="
    assert len((await client.get(path + "output_truncated")).json()["items"]) == 1
    assert (await client.get(path + "stream_error")).json()["items"] == []


async def test_d03_permissions(db, client, test_app):
    agent = UUID(await seed_agent(owner=OTHER_USER_ID, grant_to_me=True))
    await record(db, agent, tokens=3, cost="0.01")
    await record(db, agent, user=OTHER_USER_ID, tokens=540, cost="0.55", linked=True)
    await db.commit()
    path = f"{BASE}/agents/{agent}"
    for extra in ([], [(ME, "can_view_config", agent)], [(ME, "can_edit", agent)]):
        with authz_override(test_app, enforce((ME, "can_run", agent), *extra)):
            result = await client.get(path + "/performance")
            assert result.status_code == 200, result.text
            full = bool(extra and extra[0][1] == "can_edit")
            assert result.json()["scope"]["kind"] == ("agent" if full else "self")
            assert result.json()["settled"]["tokens"] == (543 if full else 3)
            assert (await client.get(path + "/performance?scope=agent")).status_code == (
                200 if full else 404
            )
            assert (await client.get(path + "/runs?scope=agent")).status_code == 404
            assert len((await client.get(path + "/runs?scope=self")).json()["items"]) == 1
    with authz_override(test_app, enforce()):
        for end in ("/performance", "/runs?scope=self"):
            assert (await client.get(path + end)).status_code == 404


async def test_old_detail_cursor_loses_scope_before_another_page(db, client, test_app):
    agent = UUID(await seed_agent(owner=OTHER_USER_ID, grant_to_me=True))
    await record(db, agent, tokens=1, cost="0.01")
    await record(db, agent, tokens=2, cost="0.02")
    other = await record(db, agent, user=OTHER_USER_ID, tokens=540, cost="5.40")
    await db.commit()
    path = f"{BASE}/agents/{agent}"
    viewer = [(ME, "can_run", agent), (ME, "can_view_config", agent)]
    with authz_override(test_app, enforce(*viewer, (ME, "can_edit", agent))):
        full = (await client.get(path + "/performance")).json()
        assert full["settled"]["tokens"] == 543
        query = {"as_of": full["as_of"], "scope": "self", "limit": 1}
        first = await client.get(path + "/runs", params=query)
        assert first.json()["total"] == 2
        assert str(other.conversation_id) not in first.text
        cursor = first.json()["next_cursor"]
        assert cursor

    next_page = {**query, "cursor": cursor}
    with authz_override(test_app, enforce(*viewer)):
        previous = {"as_of": full["as_of"], "scope": "agent"}
        denied = await client.get(path + "/performance", params=previous)
        assert denied.status_code == 404 and "settled" not in denied.text
        current = (await client.get(path + "/performance")).json()
        assert current["scope"]["kind"] == "self" and current["settled"]["tokens"] == 3
        second = await client.get(path + "/runs", params=next_page)
        assert len(second.json()["items"]) == 1 and second.json()["next_cursor"] is None
        assert str(other.conversation_id) not in second.text

    with authz_override(test_app, enforce()):
        revoked = await client.get(path + "/runs", params=next_page)
        assert revoked.status_code == 404
        assert str(agent) not in revoked.text and "items" not in revoked.text


async def test_detail_cursor_is_bound_to_agent_even_when_protected_rows_match(db, client):
    from app.models.organization import Tenant
    from app.schemas.conversation_gate import WEB_PUBLISHED_KEY

    first = UUID(await seed_agent(owner=TEST_USER_ID))
    second = UUID(await seed_agent(owner=TEST_USER_ID))
    now = datetime.now(UTC).replace(tzinfo=None)
    for agent in (first, second):
        for seconds in (1, 2):
            await record(db, agent, when=now - timedelta(seconds=seconds))
    await db.execute(update(Tenant).values(settings={WEB_PUBLISHED_KEY: True}))
    await db.commit()
    query = {"scope": "self", "limit": 1}
    page = (await client.get(f"{BASE}/agents/{first}/runs", params=query)).json()
    assert page["next_cursor"] and page["total"] == 2
    path = f"{BASE}/agents/{second}/runs"
    query["as_of"] = page["as_of"]
    fresh = await client.get(path, params=query)
    assert fresh.json()["items"] == page["items"] and "conversation_id" not in fresh.text
    stale = await client.get(path, params={**query, "cursor": page["next_cursor"]})
    assert stale.status_code == 409 and "items" not in stale.text


async def grant(db, tenant=False, role="auditor"):
    from app.models.organization import OrganizationRoleGrant, TenantRoleGrant

    if tenant:
        grant = TenantRoleGrant(tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID, role=role)
    else:
        grant = OrganizationRoleGrant(
            role=role, principal_type="user", principal_id=TEST_USER_ID, **SCOPE
        )
    db.add(grant)
    await db.commit()
    return grant


@pytest.mark.parametrize("role", ["admin", "auditor"])
async def test_admin_scope_and_revocation(client, db, role):
    from app.models.organization import Organization, Tenant

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    await record(db, agent)
    await db.commit()
    assert (await client.get(BASE + "/overview")).status_code == 404
    permission = await grant(db, role=role)
    for tab in ("overview", "agents", "organizations", "costs"):
        response = await client.get(BASE + "/" + tab)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        assert (await client.get(BASE + "/" + tab + "?scope=tenant")).status_code == 404
    assert (await client.get(BASE + f"/agents/{agent}/runs?scope=org")).status_code == 404
    await db.delete(permission)
    await db.commit()
    assert (await client.get(BASE + "/overview")).status_code == 404
    org = Organization(tenant_id=TEST_TENANT_ID, name="Other", slug="other")
    db.add(org)
    await grant(db, True, role)
    res = await client.get(BASE + "/overview?scope=tenant")
    assert len(res.json()["organizations"]) == 2
    res = await client.get(BASE + f"/overview?org_id={org.id}&scope=org")
    assert res.json()["started"] == 0
    assert {o["id"] for o in res.json()["organizations"]} == {str(org.id), str(TEST_ORG_ID)}
    items = (await client.get(BASE + f"/organizations?org_id={org.id}&scope=org")).json()
    assert [o["id"] for o in items["items"]] == [str(org.id)]
    assert (await client.get(BASE + f"/overview?org_id={uuid4()}")).status_code == 404
    assert (
        await client.get(BASE + f"/agents/{agent}/performance?org_id={org.id}&scope=org")
    ).status_code == 404
    await db.execute(
        update(Tenant).where(Tenant.id == TEST_TENANT_ID).values(settings={"kind": "personal"})
    )
    await db.commit()
    assert (await client.get(BASE + "/overview?scope=tenant")).status_code == 404
    assert (await client.get(BASE + f"/agents/{agent}/performance")).status_code == 200


@pytest.mark.parametrize("scope", ["org", "tenant"])
async def test_revoked_admin_cannot_replay_snapshot_or_list_cursor(client, db, scope):
    agent = UUID(await seed_agent(owner=OTHER_USER_ID))
    await seed_agent(owner=OTHER_USER_ID)
    await record(db, agent, user=OTHER_USER_ID, tokens=540, cost="5.40")
    role = await grant(db, tenant=scope == "tenant")
    path = f"{BASE}/agents/{agent}"
    report = (await client.get(path + "/performance", params={"scope": scope})).json()
    assert report["started"] == 1 and not report["can_list"]
    snapshot = {"scope": scope, "as_of": report["as_of"]}
    assert (await client.get(path + "/runs", params=snapshot)).status_code == 404
    for tab in ("overview", "organizations", "costs"):
        assert (await client.get(f"{BASE}/{tab}", params=snapshot)).status_code == 200
    listing = await client.get(BASE + "/agents", params={**snapshot, "limit": 1})
    cursor = listing.json()["next_cursor"]
    assert cursor
    await db.delete(role)
    await db.commit()
    for endpoint in ("overview", "agents", "organizations", "costs", f"agents/{agent}/performance"):
        params = {**snapshot, "limit": 1, "cursor": cursor} if endpoint == "agents" else snapshot
        denied = await client.get(f"{BASE}/{endpoint}", params=params)
        assert denied.status_code == 404, endpoint
        assert str(agent) not in denied.text
        assert all(key not in denied.text for key in ("started", "items", "billing", "settled"))

    await grant(db, role="admin")
    restored = await client.get(path + "/performance", params={**snapshot, "scope": "org"})
    assert restored.json()["started"] == 1 and not restored.json()["can_list"]
    assert (await client.get(path + "/performance?scope=tenant")).status_code == 404


async def test_attention_and_stable_cursor(client, db):
    from app.models.daily_spend_user import DailySpendUser
    from app.models.execution_contract import CompanyCharge
    from app.models.organization import Organization

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    for i in range(20):
        await record(db, agent, status="completed" if i < 17 else "failed", elapsed=i)
    await db.commit()
    await seed_agent(owner=TEST_USER_ID, name="Second")
    await seed_agent(owner=TEST_USER_ID, name="Third")
    await db.execute(update(Organization).values(monthly_spend_limit=10))
    today = datetime.now(UTC).date()
    db.add(DailySpendUser(**SCOPE, date=today, user_id=TEST_USER_ID, total_cost_usd="8.01"))
    for direction in (1, 1, -1):
        db.add(
            CompanyCharge(
                tenant_id=TEST_TENANT_ID,
                event_id=uuid4(),
                occurred_on=today,
                source_kind="fixture",
                direction=direction,
                amount_usd=2,
            )
        )
    await grant(db, True)
    summary = (await client.get(BASE + "/overview?scope=tenant")).json()
    assert summary["fail_attention"]["count"] == summary["limit_attention"]["count"] == 1
    assert summary["eligible"] == 3 and summary["active"] == 1
    assert Decimal(summary["billing"]["amount"]) == Decimal("10.01")
    assert Decimal(summary["billing"]["company_only"]) == 2
    first = (await client.get(BASE + "/agents?attention=fail")).json()
    assert first["items"] == [summary["fail_attention"]["first"]]
    high = (await client.get(BASE + "/costs?attention=limit")).json()
    assert high["items"] == [summary["limit_attention"]["first"]]
    path = BASE + "/agents?limit=1"
    one = (await client.get(path)).json()
    cursor = one["next_cursor"]
    two = (await client.get(path + "&cursor=" + cursor)).json()
    three = (await client.get(path + "&cursor=" + two["next_cursor"])).json()
    assert len({x["items"][0]["id"] for x in (one, two, three)}) == 3
    assert three["next_cursor"] is None
    assert (await client.get(path + "&cursor=" + cursor + "&period=7d")).status_code == 409
    await db.execute(update(ConversationRun).values(status="failed"))
    await db.commit()
    assert (await client.get(path + "&cursor=" + cursor)).status_code == 409
    for bad in (
        "idle=yes",
        "attention=limit",
        "period=all",
        "order=bad",
        "limit=101",
        "path=all",
        "user_id=test",
    ):
        assert (await client.get(BASE + "/agents?" + bad)).status_code == 422


async def test_window_and_exclusions(client, db):
    from zoneinfo import ZoneInfo

    from app.models.agent import Agent
    from app.models.organization import Tenant
    from app.services.analytics.window import Window, utc_naive
    from app.tenancy.limit_usage import period_of

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    now = datetime.now(UTC) - timedelta(seconds=3)
    w = Window(now, ZoneInfo("Asia/Seoul"), 7)
    for when in [
        w.start,
        w.start - timedelta(seconds=1),
        w.end,
        w.end - w.shift - timedelta(seconds=1),
        w.end - w.shift,
        w.start - w.shift,
    ]:
        await record(db, agent, when=utc_naive(when), elapsed=-1)
    for source in (
        "room",
        "settings_test",
        "independent_job",
        "api",
        "workflow",
        "secret",
        "evaluation",
    ):
        await record(db, agent, when=utc_naive(w.start), source=source)
    for key, value in (
        ("invoker_type", "service"),
        ("run_source", "API"),
        ("org_id", uuid4()),
        ("parent_run_id", uuid4()),
    ):
        row = await record(db, agent, when=utc_naive(w.start))
        setattr(row, key, value)
    await db.execute(update(Tenant).values(settings={"timezone": "Asia/Seoul"}))
    await db.commit()
    path = f"{BASE}/agents/{agent}/performance"
    data = (await client.get(path, params={"period": "7d", "as_of": now.isoformat()})).json()
    assert data["started"] == 1 and data["previous"]["started"] == 2
    assert data["latency_ms"]["p95"] is None
    assert (await client.get(path + "?as_of=2000-01-01T00:00:00Z")).status_code == 409
    spring = Window(datetime(2026, 3, 9, 12, tzinfo=UTC), ZoneInfo("America/New_York"), 7)
    assert utc_naive(spring.start) == datetime(2026, 3, 3, 5)
    assert (spring.end - spring.shift).hour == spring.end.hour
    assert period_of({}, datetime(2026, 10, 31, 18, tzinfo=UTC)).key == "2026-10"
    await db.execute(update(Agent).values(status="inactive"))
    await db.commit()
    assert (await client.get(path)).status_code == 404


async def test_delegated_usage_requires_personal_caller_and_settled_payer(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    mine = await record(db, agent, tokens=3, cost="0.03", linked=True)
    delegated = await record(db, agent, tokens=40, cost="0.40")
    reassigned = await record(db, agent, tokens=500, cost="5.00", linked=True)
    await db.execute(
        update(TokenUsage)
        .where(TokenUsage.run_id == mine.id)
        .values(on_behalf_of_user_id=OTHER_USER_ID, credential_subject_user_id=OTHER_USER_ID)
    )
    await db.execute(
        update(TokenUsage)
        .where(TokenUsage.run_id == delegated.id)
        .values(
            caller_user_id=OTHER_USER_ID,
            resource_owner_user_id=TEST_USER_ID,
            on_behalf_of_user_id=TEST_USER_ID,
            credential_subject_user_id=TEST_USER_ID,
        )
    )
    usage_id = await db.scalar(select(TokenUsage.id).where(TokenUsage.run_id == reassigned.id))
    await db.execute(
        update(SpendEvent).where(SpendEvent.usage_id == usage_id).values(user_id=OTHER_USER_ID)
    )
    await db.commit()

    path = f"{BASE}/agents/{agent}/performance"
    personal = (await client.get(path + "?scope=self")).json()
    full = (await client.get(path + "?scope=agent")).json()
    assert personal["started"] == full["started"] == 3
    assert personal["settled"]["tokens"] == 3
    assert Decimal(personal["settled"]["amount"]) == Decimal("0.03")
    assert full["settled"]["tokens"] == 543
    assert Decimal(full["settled"]["amount"]) == Decimal("5.43")


async def test_receipts_and_denominator(client, db):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    for price in (None, 0, "2.40"):
        await record(db, agent, tokens=1, cost=price, status="canceled")
    usage = await db.scalar(select(TokenUsage).where(TokenUsage.estimated_cost > 0))
    db.add(SpendEvent(tenant_id=TEST_TENANT_ID, event_id=uuid4(), usage_id=usage.id))
    await db.commit()
    path = f"{BASE}/agents/{agent}/performance"
    response = (await client.get(path)).json()
    settled = response["settled"]
    assert settled["pending"] == settled["missing_count"] == settled["sample_count"] == 1
    assert Decimal(settled["amount"]) == 0 and response["success"]["value"] is None
    await db.execute(
        update(SpendEvent).values(
            settled_at=datetime.now(UTC),
            spent_on=datetime.now(UTC).date(),
            agent_id=agent,
            org_id=TEST_ORG_ID,
            user_id=TEST_USER_ID,
            tokens_in=1,
            tokens_out=0,
            cost_usd="1.20",
        )
    )
    await db.commit()
    assert Decimal((await client.get(path)).json()["settled"]["amount"]) == Decimal("1.20")


async def test_unavailable_access_and_recovery(client, test_app, db):
    from app.authz.service import AuthzService
    from tests.authz.agent_route_fixture import DownAuthz

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    path = f"{BASE}/agents/{agent}/performance"
    with authz_override(
        test_app, AuthzService(DownAuthz(), mode="enforce", enforce_types=frozenset({"agent"}))
    ):
        assert (await client.get(path)).status_code == 503
    assert (await client.get(path)).json()["coverage"] == "empty"
    await record(db, agent, status="interrupted")
    await db.commit()
    assert (await client.get(path)).json()["started"] == 1


async def test_mixed_days_and_resume(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    now = datetime.now(UTC).replace(tzinfo=None)
    for n in range(19):
        await record(db, agent, elapsed=n, when=now - timedelta(days=1))
    await record(db, agent, elapsed=5000)
    parent = await record(db, agent, status="interrupted")
    db.add(
        ConversationRun(
            agent_id=agent,
            conversation_id=parent.conversation_id,
            user_id=TEST_USER_ID,
            source="resume",
            parent_run_id=parent.id,
            started_at=now,
            status="running",
            run_source="CHAT",
            invoker_type="user",
            recovery_attempts=2,
            **SCOPE,
        )
    )
    await db.commit()
    path = f"{BASE}/agents/{agent}"
    data = (await client.get(path + "/performance")).json()
    assert data["started"] == 22 and data["latency_ms"]["p95"] == 18
    assert sum(r["started"] for r in data["daily"]) == 22
    assert data["outcomes"]["running"] == data["outcomes"]["interrupted"] == 1
    assert (await client.get(path + "/runs?scope=self&day=1999-12-31")).status_code == 422


async def test_pending_unpriced_and_adjustments_not_presented_as_free(client, db):
    from app.models.execution_contract import CompanyCharge

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    for price in (None, 0, 1):
        await record(db, agent, cost=price, tokens=4)
    usage = await db.scalar(select(TokenUsage).where(TokenUsage.estimated_cost > 0))
    db.add(SpendEvent(tenant_id=TEST_TENANT_ID, event_id=uuid4(), usage_id=usage.id))
    db.add(
        CompanyCharge(
            tenant_id=TEST_TENANT_ID,
            event_id=uuid4(),
            occurred_on=datetime.now(UTC).date(),
            source_kind="fixture",
            direction=-1,
            amount_usd=1,
        )
    )
    await grant(db, True)
    data = (await client.get(BASE + "/costs?scope=tenant")).json()
    assert data["billing"]["pending"] == data["billing"]["missing_count"] == 1
    assert data["billing"]["adjustments"] == 1
    assert data["billing"]["status"] == "partial"
    assert Decimal(data["billing"]["amount"]) == -1
    org = (await client.get(BASE + "/costs?scope=org")).json()
    assert org["billing"]["company_only"] is None
    assert org["billing"]["adjustments"] == 0


async def test_outside_agent_dates_and_invalid_query(client, db):
    from app.models.agent import Agent

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    path = BASE + f"/agents/{agent}/performance"
    await record(db, agent)
    await db.commit()
    response = (await client.get(path)).json()
    assert response["daily"][0]["coverage"] == "not_collected"
    assert response["daily"][-1]["coverage"] == "partial"
    assert (await client.get(path + "?scope=agent&scope=self")).status_code == 422
    await db.execute(update(Agent).values(archived_at=datetime.now(UTC)))
    await db.commit()
    assert (await client.get(path)).status_code == 404


@pytest.mark.parametrize(
    ("limit", "amount", "ratio", "high"),
    [
        ("0", "0", None, False),
        (None, "2", None, False),
        ("10", "8", 0.8, False),
        ("10", "11", 1.1, True),
    ],
)
async def test_limit_threshold_and_period_independence(client, db, limit, amount, ratio, high):
    from app.models.daily_spend_user import DailySpendUser
    from app.models.organization import Organization

    await seed_agent(owner=TEST_USER_ID)
    await db.execute(update(Organization).values(monthly_spend_limit=limit))
    db.add(
        DailySpendUser(
            **SCOPE, date=datetime.now(UTC).date(), user_id=TEST_USER_ID, total_cost_usd=amount
        )
    )
    await grant(db)
    budgets = []
    for period in ("7d", "90d"):
        data = (await client.get(BASE + "/costs?period=" + period)).json()
        assert data["limit_attention"]["count"] == int(high)
        budgets.append(data["items"][0]["budget"])
    assert budgets[0] == budgets[1]
    assert budgets[0]["ratio"] == ratio


@pytest.mark.parametrize("owner", [TEST_USER_ID, OTHER_USER_ID])
async def test_profile_exclusion_independent_of_name_or_agent_owner(db, client, owner):
    from app.models.agent import AGENT_RUNTIME_PROFILE_BUILDER, Agent
    from app.models.daily_spend_user import DailySpendUser

    ordinary = UUID(await seed_agent(owner=TEST_USER_ID, name="몰디"))
    hidden = UUID(await seed_agent(owner=owner, name="몰디"))
    await db.execute(
        update(Agent)
        .where(Agent.id == hidden)
        .values(runtime_profile=AGENT_RUNTIME_PROFILE_BUILDER)
    )
    await record(db, ordinary, tokens=3, cost="0.01", linked=True)
    await record(db, hidden, tokens=90, cost="0.09", linked=True)
    db.add(
        DailySpendUser(
            **SCOPE,
            user_id=TEST_USER_ID,
            date=datetime.now(UTC).date(),
            total_tokens_in=93,
            total_cost_usd="0.10",
        )
    )
    await grant(db, True)
    for scope in ("org", "tenant"):
        overview = (await client.get(f"{BASE}/overview?scope={scope}")).json()
        assert overview["active"] == overview["eligible"] == overview["started"] == 1
        assert Decimal(overview["billing"]["amount"]) == Decimal("0.10")
        listing = (await client.get(f"{BASE}/agents?scope={scope}")).json()
        assert [r["id"] for r in listing["items"]] == [str(ordinary)]
        assert Decimal(str(listing["items"][0]["cost"])) == Decimal("0.01")
        reports = (await client.get(f"{BASE}/organizations?scope={scope}")).json()
        assert reports["items"][0]["started"] == 1
    for scope in ("self", "agent", "org", "tenant"):
        assert (
            await client.get(f"{BASE}/agents/{hidden}/performance?scope={scope}")
        ).status_code == 404
        allowed = await client.get(f"{BASE}/agents/{ordinary}/performance?scope={scope}")
        assert allowed.json()["settled"]["tokens"] == 3
    assert (await client.get(f"{BASE}/agents/{hidden}/runs?scope=self")).status_code == 404
    mine = (await client.get("/api/usage/summary?period=7d")).json()
    assert mine["total_tokens"] == 93
    assert [r["total_tokens"] for r in mine["by_agent"]] == [3]


async def test_private_history_links_require_own_readable_web_chat(client, db, test_app):
    from app.guardrails.pinning import ADMISSION_METADATA_KEY
    from app.models.organization import Tenant
    from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    mine = await record(db, agent)
    other = await record(db, agent, user=OTHER_USER_ID)
    await db.execute(update(Tenant).values(settings={WEB_PUBLISHED_KEY: False}))
    await db.commit()
    path = f"{BASE}/agents/{agent}/runs?scope=self"

    for config in (True, False):
        grants = [(ME, "can_run", agent)]
        if config:
            grants.append((ME, "can_view_config", agent))
        with authz_override(test_app, enforce(*grants)):
            result = await client.get(path)
            assert "PRIVATE" not in result.text and str(other.conversation_id) not in result.text
            (row,) = result.json()["items"]
            assert row["conversation_id"] == str(mine.conversation_id)
            assert row["can_trace"] is config

    for values in ({WEB_PUBLISHED_KEY: True, SETTINGS_KEY: {}}, {WEB_PUBLISHED_KEY: "invalid"}):
        await db.execute(update(Tenant).values(settings=values))
        await db.commit()
        result = await client.get(path)
        assert result.status_code == 200 and "conversation_id" not in result.text
    await db.execute(update(Tenant).values(settings={WEB_PUBLISHED_KEY: False}))
    mine.metadata_json = {ADMISSION_METADATA_KEY: {"surface": "web_chat", "mode": "enforce"}}
    await db.commit()
    assert "conversation_id" not in (await client.get(path)).text


async def test_cost_sorting_and_attention_share_same_decimal_evidence(client, db):
    first = UUID(await seed_agent(owner=TEST_USER_ID))
    second = UUID(await seed_agent(owner=TEST_USER_ID, name="Second"))
    for _ in range(20):
        await record(db, first, status="failed", tokens=1, cost="0.50", linked=True)
    await record(db, second, tokens=3, cost="2.01")
    await grant(db)
    overview = (await client.get(BASE + "/overview")).json()
    params = {"as_of": overview["as_of"], "sort": "cost", "order": "desc"}
    listing = (await client.get(BASE + "/agents", params=params)).json()
    assert [item["id"] for item in listing["items"]] == [str(first), str(second)]
    assert overview["fail_attention"]["first"] == listing["items"][0]
    assert all(isinstance(r["cost"], str) for r in listing["items"])
    assert Decimal(listing["items"][0]["cost"]) == 10
    trend = listing["items"][0]["trend"]
    assert len(trend) == 30 and trend[0]["started"] is None
    assert sum(day["started"] for day in trend if day["started"] is not None) == 20


async def test_previous_daily_costs_and_empty_run_period(client, db):
    from app.models.organization import Tenant

    await db.execute(update(Tenant).values(settings={"timezone": "UTC"}))
    await db.commit()
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    now = datetime.now(UTC).replace(tzinfo=None)
    await record(db, agent, when=now - timedelta(days=10), tokens=3, cost="2.40")
    usage = await db.scalar(select(TokenUsage))
    usage.created_at = now - timedelta(days=10)
    await record(db, agent, when=now - timedelta(days=8), tokens=2, cost="0.30", linked=True)
    await db.commit()
    data = (await client.get(f"{BASE}/agents/{agent}/performance?period=7d")).json()
    assert not data["started"] and data["has_history"]
    cost = data["settled"]
    assert Decimal(cost["amount"]) == Decimal("0.30")
    assert Decimal(cost["previous_daily"][str(usage.created_at.date())]) == Decimal("2.40")
    assert cost["sample_count"] == 1 and cost["tokens"] == 2


async def test_unknown_prices_are_not_free_in_admin_totals(client, db):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    await record(db, agent, tokens=2, cost=None)
    await grant(db, True)
    for scope in ("org", "tenant"):
        data = (await client.get(BASE + "/costs?scope=" + scope)).json()
        assert data["billing"]["amount"] is None
        assert data["items"][0]["amount"] is None
        assert data["items"][0]["missing_count"] == 1
    await record(db, agent, tokens=3, cost=0, linked=True)
    await db.commit()
    data = (await client.get(BASE + "/costs")).json()
    assert Decimal(data["billing"]["amount"]) == 0
    assert data["billing"]["status"] == "partial"


async def test_personal_invalid_timezone_and_collection_boundary(client, db):
    from app.models.organization import Organization, Tenant

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    await db.execute(update(Tenant).values(settings={"kind": "personal"}))
    await db.execute(update(Organization).values(settings={"timezone": "missing/zone"}))
    await db.commit()
    data = (await client.get(f"{BASE}/agents/{agent}/performance")).json()
    assert data["window"]["timezone"] == "UTC"
    assert data["collected_from"] == data["daily"][-1]["day"]
    assert data["daily"][-2]["coverage"] == "not_collected"


@pytest.mark.parametrize("section", ["timing", "settled"])
async def test_optional_sections_retry_without_losing_current_scope(
    db, client, monkeypatch, section
):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    await record(db, agent, tokens=10, cost="2.00", elapsed=123)
    await db.commit()
    execute = AsyncSession.execute

    async def fail_section(self, statement, *args, **kwargs):
        key = "conversation_run_metrics" if section == "timing" else "token_usages"
        if key in str(statement):
            raise OperationalError("read", (), Exception("PRIVATE"))
        return await execute(self, statement, *args, **kwargs)

    path = f"{BASE}/agents/{agent}/performance?scope=self"
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "execute", fail_section)
        result = await client.get(path)
        assert result.status_code == 200 and "PRIVATE" not in result.text
        data = result.json()
        assert data["started"] == 1 and data["unavailable"] == [section]
        if section == "timing":
            assert data["latency_ms"]["p95"] is None and Decimal(data["settled"]["amount"]) == 2
        else:
            assert data["latency_ms"]["p95"] == 123 and data["settled"] is None
    restored = (await client.get(path, params={"scope": "self", "as_of": data["as_of"]})).json()
    assert restored["unavailable"] == []
    assert restored["latency_ms"]["p95"] == 123 and Decimal(restored["settled"]["amount"]) == 2


async def test_room_chat_and_resume_stay_out_of_web_reports(db, client):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    conversations = {}
    for source, price in (("ui", "0.01"), ("draft", "0.02"), ("room", "9.00")):
        parent = await record(
            db, agent, source=source, status="interrupted", tokens=1, cost=price, linked=True
        )
        conversations[source] = str(parent.conversation_id)
        db.add(
            ConversationRun(
                agent_id=agent,
                conversation_id=parent.conversation_id,
                user_id=TEST_USER_ID,
                source="resume",
                parent_run_id=parent.id,
                started_at=datetime.now(UTC).replace(tzinfo=None),
                status="completed",
                run_source="CHAT",
                invoker_type="user",
                **SCOPE,
            )
        )
    await db.commit()
    path = f"{BASE}/agents/{agent}"
    assert (await client.get(path + "/performance?scope=org")).status_code == 404
    await grant(db)
    for scope in ("self", "agent", "org"):
        result = await client.get(path + "/performance", params={"scope": scope})
        assert result.status_code == 200
        data = result.json()
        assert data["started"] == 4
        assert data["outcomes"]["completed"] == data["outcomes"]["interrupted"] == 2
        assert Decimal(data["settled"]["amount"]) == Decimal("0.03")
    details = await client.get(path + "/runs?scope=self")
    assert details.status_code == 200
    assert len(details.json()["items"]) == 4
    assert conversations["room"] not in details.text
    overview = await client.get(BASE + "/overview?scope=org")
    assert overview.status_code == 200
    assert overview.json()["started"] == 4
    agents = await client.get(BASE + "/agents?scope=org")
    assert agents.status_code == 200
    row = next(item for item in agents.json()["items"] if item["id"] == str(agent))
    assert row["started"] == 4
    assert Decimal(row["cost"]) == Decimal("0.03")


@pytest.mark.parametrize("price", [None, 0.0, 0.12])
async def test_replayed_settlement_preserves_unknown_and_explicit_zero(db, client, price):
    from dataclasses import replace

    from app.hooks.base import ModelCharge
    from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
    from app.services.spend_events import pending
    from app.services.spend_flush import write_daily_spend
    from tests.conftest import TestSession
    from tests.test_conversation_run_metrics_service import _snapshot

    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    run = await record(db, agent)
    await db.delete(await db.get_one(ConversationRunMetrics, run.id))
    await db.flush()
    charge = ModelCharge(event_id=uuid4(), tokens_in=8, tokens_out=4, cost_usd=price)
    snapshot = replace(
        _snapshot(), terminal_state="completed", estimated_cost=price, model_charges=(charge,)
    )
    for _ in range(2):
        await persist_run_metrics_and_usage(db, run=run, snapshot=snapshot, model_name="fixture")
    await grant(db, True)
    path = f"{BASE}/agents/{agent}/performance?scope=self"
    unsettled = (await client.get(path)).json()["settled"]
    assert unsettled["pending"] == 1 and unsettled["amount"] is None
    entries = await pending(TEST_TENANT_ID, TestSession, 10)
    assert [entry.event_id for entry in entries] == [charge.event_id]
    for _ in range(2):
        await write_daily_spend(db, entries)
        await db.commit()
    report = (await client.get(path)).json()
    assert report["started"] == 1
    linked = report["settled"]
    assert linked["tokens"] == 12 and linked["pending"] == 0
    assert linked["sample_count"] == int(price is not None)
    assert len(linked["daily"]) == int(price is not None)
    for scope in ("org", "tenant"):
        costs = (await client.get(f"{BASE}/costs?scope={scope}")).json()
        listing = (await client.get(f"{BASE}/agents?scope={scope}")).json()
        assert listing["items"][0]["cost"] == linked["amount"]
        for evidence in (linked, costs["billing"], costs["items"][0]):
            assert evidence["missing_count"] == int(price is None)
            if price is None:
                assert evidence["amount"] is None
            else:
                assert Decimal(evidence["amount"]) == Decimal(str(price))


async def _book_auxiliary_call(purpose, input_price, output_price, *, reported=None):
    from app.llm_gateway.contracts import CallSpec, LogicalCall, Outcome, Route, RouteCall, Usage
    from app.llm_gateway.ledger import PostgresLedger
    from tests.conftest import TestSession

    spec = CallSpec(purpose, TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    route = Route("openai", "fixture", "", input_price=input_price, output_price=output_price)
    call = RouteCall(LogicalCall(), spec, route, 10, 4, sends=1)
    ledger = PostgresLedger(TestSession)
    ticket = await ledger.open(call)
    await ledger.close(call, ticket, Outcome("success", Usage(10, 4, provider_cost=reported)))


@pytest.mark.parametrize(
    ("purpose", "input_price", "output_price", "reported", "unknown"),
    [
        ("memory", None, Decimal("0.01"), None, True),
        ("workflow_node", Decimal("0.003"), None, None, True),
        ("workflow_edit", Decimal(0), Decimal(0), None, False),
        ("memory", None, None, Decimal(0), False),
    ],
)
async def test_unlinked_gateway_receipts_distinguish_missing_prices_from_free_calls(
    client, db, purpose, input_price, output_price, reported, unknown
):
    await seed_agent(owner=TEST_USER_ID)
    await grant(db, tenant=True)
    await _book_auxiliary_call(purpose, input_price, output_price, reported=reported)
    assert await db.scalar(select(TokenUsage.id)) is None
    for scope in ("org", "tenant"):
        data = (await client.get(f"{BASE}/costs?scope={scope}")).json()
        for cost in (data["billing"], data["items"][0]):
            assert cost["missing_count"] == int(unknown)
            assert cost["status"] == ("partial" if unknown else "ready")
            if unknown:
                assert cost["amount"] is None
            else:
                assert Decimal(cost["amount"]) == 0


async def test_unpriced_auxiliary_call_keeps_the_known_subtotal_and_other_org_history(client, db):
    from app.models.organization import Organization

    await seed_agent(owner=TEST_USER_ID)
    other = Organization(tenant_id=TEST_TENANT_ID, name="Other", slug="other")
    db.add(other)
    await db.flush()
    now = datetime.now(UTC)
    db.add(
        SpendEvent(
            tenant_id=TEST_TENANT_ID,
            org_id=other.id,
            event_id=uuid4(),
            spent_on=now.date(),
            settled_at=now,
            cost_usd=Decimal(0),
        )
    )
    await grant(db, tenant=True)
    await _book_auxiliary_call("workflow_edit", None, None)
    await _book_auxiliary_call("memory", Decimal("0.003"), Decimal("0.01"))
    data = (await client.get(f"{BASE}/costs?scope=tenant")).json()
    by_org = {item["id"]: item for item in data["items"]}
    for cost in (data["billing"], by_org[str(TEST_ORG_ID)]):
        assert cost["status"] == "partial" and cost["missing_count"] == 1
        assert Decimal(cost["amount"]) == Decimal("0.07")
    history = (await client.get(f"{BASE}/costs?scope=org&org_id={other.id}")).json()
    for cost in (history["billing"], by_org[str(other.id)]):
        assert cost["status"] == "ready" and cost["missing_count"] == 0
        assert Decimal(cost["amount"]) == 0


async def test_linked_gateway_receipts_use_their_own_prices_when_the_run_total_is_unknown(
    client, db
):
    agent = UUID(await seed_agent(owner=TEST_USER_ID))
    run = await record(db, agent, tokens=4, cost=None)
    usage_id = await db.scalar(select(TokenUsage.id).where(TokenUsage.run_id == run.id))
    now = datetime.now(UTC)
    for source in ("provider", "unknown"):
        db.add(
            SpendEvent(
                event_id=uuid4(),
                usage_id=usage_id,
                agent_id=agent,
                user_id=TEST_USER_ID,
                spent_on=now.date(),
                settled_at=now,
                cost_source=source,
                cost_usd=Decimal(0),
                tokens_in=2,
                tokens_out=0,
                **SCOPE,
            )
        )
    await grant(db, tenant=True)
    report = (await client.get(f"{BASE}/agents/{agent}/performance?scope=self")).json()
    settled = report["settled"]
    assert settled["sample_count"] == 1 and settled["tokens"] == 4
    data = (await client.get(f"{BASE}/costs?scope=tenant")).json()
    for cost in (settled, data["billing"], data["items"][0]):
        assert cost["status"] == "partial" and cost["missing_count"] == 1
        assert Decimal(cost["amount"]) == 0
