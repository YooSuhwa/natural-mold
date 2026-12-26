"""The ledger, the spans and the usage screens agree about one call on PostgreSQL."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.execution_contract import Attempt
from app.models.spend_event import SpendEvent
from app.services import gateway_activity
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
    booked = sum(row.cost_usd for row in await company.rows(SpendEvent))

    async with company.owner() as db:
        for group_by in ("purpose", "model", "day"):
            groups = await gateway_activity.call_groups(db, org, day, day, group_by)
            assert sum(group.cost_usd for group in groups) == booked
            assert sum(group.sends for group in groups) == 4
        by_purpose = {
            group.key: group
            for group in await gateway_activity.call_groups(db, org, day, day, "purpose")
        }
        chat = by_purpose["chat"]
        assert (chat.calls, chat.sends, chat.failed_sends) == (1, 3, 2)
        assert 0 < chat.estimated_cost_usd < chat.cost_usd
        assert by_purpose["private_chat"].calls == 1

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
    assert (mail.calls, mail.completed, mail.unfinished, mail.auth_rejected) == (4, 2, 1, 1)
    assert mail.duration_p95_ms == 250
