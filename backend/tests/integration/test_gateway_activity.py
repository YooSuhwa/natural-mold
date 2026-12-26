"""The ledger, the spans and the usage screens agree about one call on PostgreSQL."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.execution_contract import Attempt
from app.models.spend_event import SpendEvent
from app.services import gateway_activity, org_usage
from tests.integration.test_llm_gateway_ledger import Company, asked, company, lab
from tests.llm_gateway.fakes import Provider
from tests.observability.receiver import receiving

__all__ = ["company", "lab"]
TODAY = datetime.now(UTC).date


async def test_the_generation_costs_what_the_ledger_booked(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(httpx.ReadTimeout, "재고는 37개").install(monkeypatch)
    with receiving(monkeypatch) as received:
        await asked(company).ainvoke("창고 재고 알려줘")
        booked = sum(row.cost_usd for row in await company.rows(SpendEvent))
        assert booked > 0 and len(await company.rows(SpendEvent)) == 2

        [generation] = received.named("llm.chat")
        assert Decimal(str(generation.json("cost_details")["total"])) == booked
        ids = [span["metadata.attempt_id"] for span in received.named("llm.attempt")]
        assert ids == [str(row.attempt_id) for row in await company.rows(Attempt)]


async def test_the_usage_screen_adds_up_to_the_ledger(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(httpx.ReadTimeout, 503, "재고는 37개").install(monkeypatch)
    await asked(company).ainvoke("창고 재고 알려줘")
    private = replace(company, spec=replace(company.spec, purpose="private_chat"))
    Provider("비밀").install(monkeypatch)
    await asked(private).ainvoke("비공개 질문")
    org, day = company.spec.org_id, TODAY()
    assert org is not None
    events = await company.rows(SpendEvent)
    booked = sum(row.cost_usd for row in events)
    public = sum(row.cost_usd for row in events if row.purpose == "chat")
    assert booked > public > 0

    async with company.owner() as db:
        total = await org_usage.org_totals(db, org, day, day)
        assert total.total_cost_usd == float(booked)
        for group_by in ("purpose", "model", "day"):
            groups = await gateway_activity.call_groups(db, org, day, day, group_by)
            assert sum(group.cost_usd for group in groups) == public
            assert sum(group.sends for group in groups) == 3
        by_purpose = {
            group.key: group
            for group in await gateway_activity.call_groups(db, org, day, day, "purpose")
        }
        chat = by_purpose["chat"]
        assert (chat.calls, chat.sends, chat.failed_sends) == (1, 3, 2)
        assert 0 < chat.estimated_cost_usd < chat.cost_usd
        assert "private_chat" not in by_purpose

        page = await gateway_activity.attempt_page(db, org, day, day, limit=2)
        rest = await gateway_activity.attempt_page(
            db, org, day, day, limit=2, cursor=page.next_cursor
        )
        rows = [*page.items, *rest.items]
        assert [(row.attempt_no, row.error_kind) for row in rows] == [
            (3, None),
            (2, "server"),
            (1, "timeout"),
        ]
        assert rest.next_cursor is None and {row.purpose for row in rows} == {"chat"}
        failed = await gateway_activity.attempt_page(db, org, day, day, outcome="failed")
        assert len(failed.items) == 2
        assert not (await gateway_activity.attempt_page(db, uuid4(), day, day)).items


async def test_tools_are_counted_from_their_receipts(company: Company) -> None:
    spec, day = company.spec, TODAY()
    assert spec.org_id is not None and spec.user_id is not None
    run = ConversationRun(
        id=uuid4(),
        conversation_id=company.conversation,
        agent_id=spec.agent_id,
        user_id=spec.user_id,
        tenant_id=spec.tenant_id,
        org_id=spec.org_id,
        source="chat",
        status="completed",
    )
    now = datetime.now(UTC)
    states = ("completed", "completed", "started", "auth_rejected")
    async with company.owner() as db:
        db.add(run)
        await db.flush()
        db.add_all(
            ConversationRunToolReceipt(
                run_id=run.id,
                tenant_id=spec.tenant_id,
                org_id=spec.org_id,
                tool_call_id=f"call-{number}",
                tool_name="send_mail",
                arguments_sha256="0" * 64,
                effect_kind="external_write",
                status=status,
                owner_generation=1,
                created_at=now,
                updated_at=now + timedelta(milliseconds=250),
            )
            for number, status in enumerate(states)
        )
        await db.commit()
        [mail] = await gateway_activity.tool_groups(db, spec.org_id, day, day)
    assert (mail.calls, mail.success, mail.unknown, mail.refused) == (4, 2, 1, 1)
    assert mail.p50_ms == 250


async def test_company_auditor_reads_gateway_attempts_under_the_application_role(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import tenant_session
    from app.dependencies import CurrentUser
    from app.models.organization import TenantMember, TenantRoleGrant
    from app.models.user import User
    from app.routers.org_usage import get_org_attempts, get_org_calls, usage_org

    spec = company.spec
    assert spec.org_id and spec.user_id and spec.run_id
    auditor = CurrentUser(id=uuid4(), email=f"{uuid4()}@example.test", name="Auditor")
    async with company.owner() as setup:
        setup.add(User(id=auditor.id, email=auditor.email, name=auditor.name))
        await setup.flush()
        setup.add(TenantMember(tenant_id=spec.tenant_id, user_id=auditor.id))
        setup.add(TenantRoleGrant(tenant_id=spec.tenant_id, user_id=auditor.id, role="auditor"))
        setup.add(
            ConversationRun(
                id=spec.run_id,
                conversation_id=company.conversation,
                tenant_id=spec.tenant_id,
                org_id=spec.org_id,
                agent_id=spec.agent_id,
                user_id=spec.user_id,
                source="chat",
                status="running",
                is_active=True,
            )
        )
        await setup.commit()

    Provider(503, "확인했습니다.").install(monkeypatch)
    start = datetime.now(UTC).date()
    await asked(company).ainvoke("상태를 확인해 주세요.")
    window = (start, datetime.now(UTC).date())
    async with tenant_session(None, maker=company.app) as db:
        org = await usage_org(spec.org_id, auditor, db)
        summary = await get_org_calls("purpose", org, window, db)
        chat = next(row for row in summary.items if row.key == "chat")
        assert (chat.calls, chat.sends, chat.failed) == (1, 2, 1)
        assert chat.cost_usd == summary.total_cost_usd > 0
        page = await get_org_attempts(None, 50, None, org, window, db)
        assert {item.status for item in page.items} == {"failed", "success"}
        assert all(item.run_id == spec.run_id for item in page.items)


async def test_activity_indexes_and_approval_window(company: Company) -> None:
    day = TODAY()
    org = company.spec.org_id
    assert org is not None
    async with company.owner() as db:
        indexes = set(
            await db.scalars(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )
        )
        assert {
            "ix_approval_grants_org_created",
            "ix_execution_attempts_org_started",
            "ix_run_tool_receipts_org_created",
        } <= indexes
        assert not await gateway_activity.approval_groups(db, org, day, day)
