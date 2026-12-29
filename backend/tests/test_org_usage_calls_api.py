from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval_grant import ApprovalGrant
from app.models.conversation_run import ConversationRunToolReceipt
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Attempt
from app.models.spend_event import SpendEvent
from tests.authz.d04_support import OTHER_ORG_ID
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import (
    FOREIGN,
    ME,
    OTHER,
    TEST_ORG_ID,
    TEST_TENANT_ID,
    grant_company_role,
    grant_org_role,
    seed_world,
)

BASE = f"/api/orgs/{TEST_ORG_ID}/usage"
NOW = datetime(2026, 2, 10, 9, tzinfo=UTC)
WINDOW = {"from": "2026-02-01", "to": "2026-02-28"}


@pytest.fixture(autouse=True)
async def _world(db: AsyncSession) -> None:
    await seed_world(db)


def _attempt(purpose: str, *, org: UUID = TEST_ORG_ID, **values: object) -> Attempt:
    return Attempt(
        **{
            "tenant_id": TEST_TENANT_ID,
            "org_id": org,
            "scope_kind": "org",
            "scope_id": org,
            "request_id": uuid4(),
            "path_id": uuid4(),
            "effect_id": uuid4(),
            "participant_id": uuid4(),
            "attempt_no": 1,
            "owner_generation": 1,
            "purpose": purpose,
            "started_at": NOW,
            "ended_at": NOW,
            "outcome": "success",
            "transport": "direct",
            "provider_request_id": f"visible-only-for-{purpose}",
            "first_token_ms": 30,
            "latency_ms": 100,
            "tokens_cached": 7,
            "cost_source": "catalog",
            **values,
        }
    )


def _spend(purpose: str | None, amount: str, *, org: UUID = TEST_ORG_ID) -> SpendEvent:
    return SpendEvent(
        tenant_id=TEST_TENANT_ID,
        event_id=uuid4(),
        user_id=ME.id,
        org_id=org,
        purpose=purpose,
        settled_at=NOW,
        spent_on=NOW.date(),
        cost_usd=Decimal(amount),
        request_count=1,
        cost_source="provider",
    )


@pytest.mark.parametrize("section", ["calls", "attempts", "tools", "approvals"])
async def test_organization_access_is_checked_before_activity(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, section: str
) -> None:
    path = f"{BASE}/{section}"
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        assert (await client.get(path, params=WINDOW)).status_code == 403
    with acting_as(test_app, FOREIGN, OTHER_ORG_ID):
        assert (await client.get(path, params=WINDOW)).status_code == 404
    await grant_company_role(db, FOREIGN.id, "auditor")
    with acting_as(test_app, FOREIGN, OTHER_ORG_ID):
        allowed = await client.get(path, params=WINDOW)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["items"] == []


async def test_settled_cost_includes_private_usage_only_in_the_organization_total(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "auditor")
    effect = uuid4()
    unsettled = _spend("chat", "5")
    unsettled.settled_at = None
    db.add_all(
        [
            DailySpendUser(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=ME.id,
                date=NOW.date(),
                total_tokens_in=10,
                total_tokens_out=5,
                total_cost_usd=Decimal("3.125"),
                request_count=3,
            ),
            _spend("chat", "1.125"),
            _spend("private_chat", "1"),
            _spend("room_router", "1"),
            _spend("memory", "0"),
            unsettled,
            _spend("chat", "9", org=OTHER_ORG_ID),
            _attempt(
                "chat", effect_id=effect, outcome="failed", error_kind="server", http_status=503
            ),
            _attempt("chat", effect_id=effect, attempt_no=2, latency_ms=300),
            _attempt("memory"),
            _attempt("workflow_node", cost_source="unknown"),
            _attempt("private_chat"),
            _attempt("room_router"),
            _attempt("chat", org=OTHER_ORG_ID),
            _attempt("outside", started_at=NOW - timedelta(days=30)),
        ]
    )
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        totals = (await client.get(BASE, params=WINDOW)).json()
        for group_by in ("day", "model", "purpose"):
            page = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": group_by})
            assert page.status_code == 200, page.text
            assert page.json()["total_cost_usd"] == totals["total_cost_usd"] == 3.125
            assert "private_chat" not in page.text and "room_router" not in page.text
            rows = {row["key"]: row for row in page.json()["items"]}
            assert sum(row["sends"] for row in rows.values()) == 4
            assert sum(row["cost_usd"] for row in rows.values()) == 1.125
            if group_by == "day":
                assert set(rows) == {"2026-02-10"}
            elif group_by == "purpose":
                assert rows["chat"] == {
                    "key": "chat",
                    "calls": 1,
                    "sends": 2,
                    "failed": 1,
                    "cost_usd": 1.125,
                    "unknown_cost_calls": 0,
                    "cache_read_tokens": 14,
                    "p50_ms": 200,
                    "p95_ms": 290,
                }
                assert rows["memory"]["cost_usd"] == 0 and rows["memory"]["unknown_cost_calls"] == 0
                assert rows["workflow_node"]["unknown_cost_calls"] == 1
        bad = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": "user"})
        assert bad.status_code == 422


async def test_cost_without_a_recorded_purpose_has_its_own_row(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "auditor")
    db.add_all(
        [
            _spend("chat", "1"),
            _spend(None, "2.5"),
            _spend("private_chat", "4"),
            _spend(None, "8", org=OTHER_ORG_ID),
            _attempt("chat"),
        ]
    )
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        for group_by in ("day", "model", "purpose"):
            page = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": group_by})
            assert page.status_code == 200, page.text
            rows = {row["key"]: row for row in page.json()["items"]}
            assert sum(row["cost_usd"] for row in rows.values()) == 3.5
            assert sum(row["calls"] for row in rows.values()) == 1
    assert {key: row["cost_usd"] for key, row in rows.items()} == {"chat": 1, "unlisted": 2.5}


async def test_models_without_a_name_share_one_row(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    from tests.authz.e07_support import company_model, foreign_tenant

    await grant_org_role(db, OTHER.id, "auditor")
    ours = await company_model(db, TEST_TENANT_ID, "Our model")
    moved = await company_model(db, await foreign_tenant(db), "Another company model")
    charge = _spend("chat", "2")
    charge.model_id = moved.id
    db.add_all(
        [
            _attempt("chat", model_id=ours.id, latency_ms=50),
            _attempt("chat", model_id=moved.id, latency_ms=100, outcome="failed"),
            _attempt("chat", model_id=uuid4(), latency_ms=200),
            _attempt("chat", latency_ms=600),
            charge,
            _spend("chat", "1"),
        ]
    )
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        page = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": "model"})
    rows = page.json()["items"]
    assert [row["key"] for row in rows] == ["unlisted", ours.display_name]
    unknown = rows[0]
    assert (unknown["calls"], unknown["sends"], unknown["failed"]) == (3, 3, 1)
    assert (unknown["cost_usd"], unknown["p50_ms"], unknown["p95_ms"]) == (3, 200, 560)


@pytest.mark.parametrize(
    ("outcome", "unknown"), [("completed", 0), ("canceled", 0), ("unknown", 1), ("conflict", 1)]
)
async def test_a_paid_evaluation_without_a_confirmed_cost_is_not_shown_as_free(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, outcome: str, unknown: int
) -> None:
    await grant_org_role(db, OTHER.id, "auditor")
    db.add(_attempt("skill_eval_paid", outcome=outcome, cost_source=None))
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        page = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": "purpose"})
    [row] = page.json()["items"]
    assert (row["key"], row["calls"], row["failed"]) == ("skill_eval_paid", 1, 0)
    assert row["unknown_cost_calls"] == unknown


async def test_attempts_page_filters_and_stable_ties(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "admin")
    saved_run = uuid4()
    db.add_all(
        [
            _attempt(
                "chat",
                attempt_id=UUID(int=1),
                outcome="failed",
                error_kind="server",
                http_status=503,
            ),
            _attempt("memory", attempt_id=UUID(int=2), run_id=saved_run),
            _attempt("private_chat"),
            _attempt("room_router"),
            _attempt("foreign", org=OTHER_ORG_ID),
            _attempt("outside", started_at=NOW - timedelta(days=30)),
        ]
    )
    await db.commit()
    url = f"{BASE}/attempts"
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        first = (await client.get(url, params={**WINDOW, "limit": 1})).json()
        assert [row["purpose"] for row in first["items"]] == ["memory"]
        assert first["items"][0]["run_id"] == str(saved_run)
        assert first["next_cursor"]
        second = (await client.get(url, params={**WINDOW, "cursor": first["next_cursor"]})).json()
        assert second["next_cursor"] is None
        [row] = second["items"]
        assert row == {
            "purpose": "chat",
            "run_id": None,
            "model": None,
            "transport": "direct",
            "status": "failed",
            "error_kind": "server",
            "http_status": 503,
            "provider_request_id": "visible-only-for-chat",
            "first_token_ms": 30,
            "cost_source": "catalog",
        }
        filtered = await client.get(url, params={**WINDOW, "error_kind": "server"})
        assert filtered.json()["items"] == [row]
        for params in [{"limit": "0"}, {"limit": "101"}, {"cursor": "invalid"}]:
            assert (await client.get(url, params=params)).status_code == 422


async def test_receipts_and_grants_keep_legacy_semantics(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "admin")
    for i, (status, outcome) in enumerate(
        [
            ("completed", "success"),
            ("completed", "tool_error"),
            ("started", "unknown"),
            ("completed", "refused"),
            ("auth_rejected", None),
            ("completed", None),
        ]
    ):
        db.add(
            ConversationRunToolReceipt(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                run_id=uuid4(),
                tool_call_id=str(i),
                tool_name="send_mail",
                resource_key="mail",
                effect_kind="external_write",
                owner_generation=1,
                status=status,
                outcome=outcome,
                arguments_sha256="0" * 64,
                created_at=NOW,
                updated_at=NOW + timedelta(milliseconds=250),
            )
        )
    for i, status in enumerate(
        ["approved", "edited", "consumed", "rejected", "expired", "invalidated", "pending"]
    ):
        db.add(
            ApprovalGrant(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                approval_request_id=uuid4(),
                run_id=uuid4(),
                tool_call_id=str(i),
                action_index=0,
                resource_key="mail",
                call_name="send_mail",
                risk_tier=2,
                args_digest="0" * 64,
                subject_user_id=ME.id,
                status=status,
                created_at=NOW,
                expires_at=NOW + timedelta(days=1),
                consumed_at=NOW if status == "consumed" else None,
                decided_at=NOW + timedelta(seconds=2 * (i + 1)) if i < 6 else None,
            )
        )
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        tools = await client.get(f"{BASE}/tools", params=WINDOW)
        assert tools.json()["items"] == [
            {
                "resource_key": "mail",
                "name": "send_mail",
                "calls": 6,
                "success": 2,
                "refused": 2,
                "unknown": 1,
                "p50_ms": 250,
            }
        ]
        grants = await client.get(f"{BASE}/approvals", params=WINDOW)
        assert grants.json()["items"] == [
            {
                "risk_tier": 2,
                "asked": 7,
                "approved": 3,
                "rejected": 1,
                "expired": 1,
                "p50_seconds": 5,
            }
        ]


async def test_all_activity_tabs_share_the_same_day_and_organization(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "auditor")
    start = NOW.replace(hour=0)
    end = start + timedelta(days=1)
    for label, at, org, tier in (
        ("before", start - timedelta(seconds=1), TEST_ORG_ID, 1),
        ("first", start, TEST_ORG_ID, 0),
        ("last", end - timedelta(seconds=1), TEST_ORG_ID, 3),
        ("after", end, TEST_ORG_ID, 1),
        ("foreign", NOW, OTHER_ORG_ID, 2),
    ):
        charge = _spend(label, "0.5", org=org)
        charge.spent_on = at.date()
        charge.settled_at = at
        db.add_all(
            [
                charge,
                _attempt(label, org=org, started_at=at, ended_at=None, outcome=None),
                ConversationRunToolReceipt(
                    tenant_id=TEST_TENANT_ID,
                    org_id=org,
                    run_id=uuid4(),
                    tool_call_id=label,
                    tool_name=label,
                    resource_key=None,
                    effect_kind="read",
                    owner_generation=1,
                    status="started",
                    arguments_sha256="0" * 64,
                    created_at=at,
                    updated_at=at,
                ),
                ApprovalGrant(
                    tenant_id=TEST_TENANT_ID,
                    org_id=org,
                    approval_request_id=uuid4(),
                    run_id=uuid4(),
                    tool_call_id=label,
                    action_index=0,
                    resource_key=label,
                    call_name=label,
                    risk_tier=tier,
                    args_digest="0" * 64,
                    subject_user_id=ME.id,
                    status="pending",
                    created_at=at,
                    expires_at=at + timedelta(days=1),
                ),
            ]
        )
    await db.commit()
    day = start.date().isoformat()
    with acting_as(test_app, OTHER, TEST_ORG_ID):

        async def rows(section: str) -> list[dict[str, object]]:
            response = await client.get(f"{BASE}/{section}", params={"from": day, "to": day})
            assert response.status_code == 200, response.text
            return response.json()["items"]

        calls = await rows("calls")
        assert {row["key"] for row in calls} == {"first", "last"}
        assert all(row["cost_usd"] == 0.5 and row["failed"] == 0 for row in calls)
        attempts = await rows("attempts")
        assert [row["purpose"] for row in attempts] == ["last", "first"]
        assert all(row["status"] == "running" for row in attempts)
        tools = await rows("tools")
        assert {row["name"] for row in tools} == {"first", "last"}
        assert all(row["unknown"] == 1 and row["p50_ms"] is None for row in tools)
        approvals = await rows("approvals")
        assert {row["risk_tier"] for row in approvals} == {0, 3}
        assert all(row["asked"] == 1 and row["p50_seconds"] is None for row in approvals)


async def test_attempt_cursor_keeps_the_error_filter_and_skips_unlisted_rows(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await grant_org_role(db, OTHER.id, "admin")
    for index, (purpose, kind) in enumerate(
        [("memory", "server"), ("private_chat", "server"), ("chat", "quota"), ("agent", "server")]
    ):
        db.add(
            _attempt(
                purpose,
                attempt_id=UUID(int=index + 1),
                outcome="failed",
                error_kind=kind,
            )
        )
    await db.commit()
    url = f"{BASE}/attempts"
    params = {**WINDOW, "error_kind": "server", "limit": "1"}
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        first = (await client.get(url, params=params)).json()
        assert first["items"][0]["purpose"] == "agent"
        cursor = first["next_cursor"]
        assert cursor
        naive = f"{NOW.replace(tzinfo=None).isoformat()}_{UUID(int=4)}"
        invalid = await client.get(url, params={**params, "cursor": naive})
        assert invalid.status_code == 422
        second = (await client.get(url, params={**params, "cursor": cursor})).json()
        assert second["items"][0]["purpose"] == "memory" and second["next_cursor"] is None


async def test_only_platform_and_current_company_model_labels_are_shown(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    from tests.authz.e07_support import company_model, foreign_tenant, platform_model

    await grant_org_role(db, OTHER.id, "admin")
    domestic = await company_model(db, TEST_TENANT_ID, "Our model")
    common = await platform_model(db, "Common model")
    moved = await company_model(db, await foreign_tenant(db), "Another company model")
    for model in (domestic, common, moved):
        db.add(_attempt("chat", model_id=model.id))
    await db.commit()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        calls = await client.get(f"{BASE}/calls", params={**WINDOW, "group_by": "model"})
        attempts = await client.get(f"{BASE}/attempts", params=WINDOW)
        for response in (calls, attempts):
            assert response.status_code == 200
            assert domestic.display_name in response.text and common.display_name in response.text
            assert moved.display_name not in response.text and str(moved.id) not in response.text


async def test_company_auditor_usage_binds_the_requested_organization(
    db: AsyncSession,
) -> None:
    from app.database import session_org, session_tenant
    from app.routers.org_usage import usage_org

    await grant_company_role(db, FOREIGN.id, "auditor")
    checked = await usage_org(TEST_ORG_ID, FOREIGN, db)
    assert checked == TEST_ORG_ID
    assert session_tenant(db) == TEST_TENANT_ID
    assert session_org(db) == TEST_ORG_ID


async def test_gateway_chat_attempts_keep_the_run_across_a_retry(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import aclosing
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from app.llm_gateway.contracts import CallSpec
    from app.llm_gateway.guard import GatewayGuard
    from app.llm_gateway.ledger import PostgresLedger
    from app.llm_gateway.transports import direct
    from app.models.agent import Agent
    from app.models.conversation_run import ConversationRun
    from app.models.execution_contract import ExecutionRequest
    from tests.authz.g03_support import seed_conversation
    from tests.conftest import TestSession
    from tests.llm_gateway.fakes import Provider, no_wait, route

    await grant_org_role(db, OTHER.id, "auditor")
    chat = await seed_conversation(db)
    agent = await db.get_one(Agent, chat.agent_id)
    run = ConversationRun(
        conversation_id=chat.id,
        agent_id=agent.id,
        user_id=ME.id,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        source="chat",
        status="running",
        is_active=True,
    )
    db.add(run)
    await db.commit()
    Provider(503, "완료").install(monkeypatch)
    spec = CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, ME.id, agent.id, run.id)
    destination = route(
        model_id=agent.model_id, input_price=Decimal("0.000001"), output_price=Decimal("0.000004")
    )
    guard = GatewayGuard.of(spec, destination, PostgresLedger(TestSession), sleep=no_wait)
    async with aclosing(direct.chat_model(guard)) as owned:
        answer = await owned.model.ainvoke("진행 상황을 알려 주세요.")
    assert answer.content == "완료"
    request = await db.scalar(select(ExecutionRequest).filter_by(source_kind="llm_run"))
    assert request and request.source_id == str(run.id)
    run.status, run.is_active = "completed", False
    await db.commit()
    for purpose, origin in (("followup", run.id), ("memory", None)):
        extra = replace(spec, purpose=purpose, run_id=None, origin_run_id=origin)
        guard = GatewayGuard.of(extra, destination, PostgresLedger(TestSession), sleep=no_wait)
        async with aclosing(direct.chat_model(guard)) as owned:
            await owned.model.ainvoke("다음 작업을 알려 주세요.")
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        response = await client.get(f"{BASE}/attempts")
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        rows = {item["status"]: item for item in items if item["purpose"] == "chat"}
        assert rows["failed"]["error_kind"] == "server"
        assert rows["failed"]["run_id"] == str(run.id)
        assert rows["success"]["run_id"] == str(run.id)
        assert rows["success"]["cost_source"] == "catalog"
        links = {item["purpose"]: item["run_id"] for item in items}
        assert links["followup"] == str(run.id)
        assert links["memory"] is None
        request.source_id = "legacy"
        await db.commit()
        legacy = await client.get(f"{BASE}/attempts")
        assert legacy.status_code == 200, legacy.text
        links = {item["purpose"]: item["run_id"] for item in legacy.json()["items"]}
        assert links["chat"] is None and links["followup"] == str(run.id)
    monkeypatch.setattr("app.agent_runtime.checkpointer.delete_thread", AsyncMock())
    removed = await client.delete(f"/api/conversations/{chat.id}")
    assert removed.status_code == 204, removed.text
