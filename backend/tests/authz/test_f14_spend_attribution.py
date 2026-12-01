"""F-14 (8.7, Q8): spend is booked to the requester inside the run's organization.

Chat bills the caller, triggers the trigger owner and Agent API the key owner — all the
run context's user — even when the agent belongs to someone else. Aggregates are keyed
``(org_id, date, target)`` and the Assistant books the caller's tokens.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.agent_stream_hooks import _hook_ctx_for_agent
from app.agent_runtime.run_metrics import RunMetricsAccumulator, TerminalRunState
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.hooks import HookResult, SpendHook
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.daily_spend_user import DailySpendUser
from app.models.token_usage import TokenUsage
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.services.spend_writer import DailySpendUpdateQueue, SpendEntry
from app.tenancy.attribution import (
    AttributionNotLoadedError,
    attribute_child,
    attribute_run,
    usage_columns,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession, seed_agent

pytestmark = pytest.mark.asyncio
OWNER, REQUESTER = uuid.uuid4(), uuid.uuid4()
ORG, OTHER_ORG, TENANT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


class _Queue:
    def __init__(self) -> None:
        self.entries: list[SpendEntry] = []

    def add(self, entry: SpendEntry) -> None:
        self.entries.append(entry)


def _cfg(requester: uuid.UUID) -> AgentConfig:
    # Trigger/API configs carry the agent owner as ``user_id``; the context is the requester.
    return AgentConfig(
        org_context=OrgContext(org_id=ORG, tenant_id=TENANT, user_id=requester),
        provider="openai",
        model_name="m",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id="t",
        user_id=str(OWNER),
        agent_id=str(uuid.uuid4()),
    )


async def test_spend_hook_bills_the_run_requester_in_the_run_org(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _Queue()
    monkeypatch.setattr("app.hooks.builtin.spend_hook.spend_queue", queue)
    ctx = _hook_ctx_for_agent(_cfg(REQUESTER))
    assert ctx is not None
    await SpendHook().async_post_call_hook(ctx, HookResult(duration_ms=1, tokens_in=3))
    [entry] = queue.entries
    assert (entry.user_id, entry.org_id, entry.tenant_id) == (REQUESTER, ORG, TENANT)
    assert entry.agent_id == ctx.agent_id


async def test_aggregates_split_by_organization_and_accumulate_within_one() -> None:
    queue = DailySpendUpdateQueue()
    queue._session_factory = TestSession  # type: ignore[assignment]

    def entry(org: uuid.UUID) -> SpendEntry:
        day = date(2026, 10, 1)
        return SpendEntry(day, REQUESTER, 2, 1, Decimal("0.5"), org_id=org, tenant_id=TENANT)

    await queue._flush_batch([entry(ORG), entry(OTHER_ORG)])
    await queue._flush_batch([entry(ORG)])
    async with TestSession() as db:
        rows = (await db.scalars(select(DailySpendUser))).all()
    totals = {row.org_id: (row.total_tokens_in, row.request_count) for row in rows}
    assert totals == {ORG: (4, 2), OTHER_ORG: (2, 1)}


@pytest.mark.parametrize("terminal", ["completed", "canceled"])
async def test_assistant_books_the_callers_tokens_once_on_terminal_write(
    client: AsyncClient, db: AsyncSession, terminal: TerminalRunState
) -> None:
    _, _, target = await seed_agent(db)
    await db.commit()
    bound = await client.put(f"/api/agents/{target.id}/assistant/conversation/settings")
    assert bound.status_code == 200, bound.text
    binding = bound.json()
    context = unit_context(target.user_id)
    carrier = await db.get(Agent, uuid.UUID(binding["runtime_agent_id"]))
    assert carrier is not None and carrier.id != target.id
    run = ConversationRun(
        conversation_id=uuid.UUID(binding["conversation_id"]),
        user_id=context.user_id,
        agent_id=carrier.id,
        source="chat",
        status=terminal,
        **attribute_run("chat", context, carrier).run_columns(),
    )
    db.add(run)
    await db.flush()
    metrics = RunMetricsAccumulator(started_at=None)
    metrics.record_private_model_usage(
        "assistant", {"usage_metadata": {"input_tokens": 5, "output_tokens": 2}}
    )
    snapshot = metrics.finalize(terminal)
    for _ in range(2):
        await persist_run_metrics_and_usage(db, run=run, snapshot=snapshot, model_name="assistant")
        await db.commit()
    (usage,) = (await db.scalars(select(TokenUsage).where(TokenUsage.run_id == run.id))).all()
    assert (usage.caller_user_id, usage.org_id, usage.tenant_id) == (
        context.user_id,
        context.org_id,
        context.tenant_id,
    )
    assert usage.agent_id == carrier.id and usage.agent_id != target.id
    assert (usage.prompt_tokens, usage.completion_tokens) == (5, 2)


class _Agent:
    def __init__(self, owner: uuid.UUID, mode: str) -> None:
        self.id, self.user_id, self.identity_mode = uuid.uuid4(), owner, mode


@pytest.mark.parametrize("source", ["trigger", "api"])
async def test_callerless_runs_act_as_owners_even_for_per_user_children(source: str) -> None:
    context = OrgContext(org_id=ORG, tenant_id=TENANT, user_id=REQUESTER)
    root = attribute_run(source, context, _Agent(OWNER, "per_user"))  # type: ignore[arg-type]
    child_owner = uuid.uuid4()
    child = attribute_child(root, _Agent(child_owner, "per_user"))  # type: ignore[arg-type]
    assert (root.caller_user_id, root.on_behalf_of_user_id) == (REQUESTER, OWNER)
    assert (child.caller_user_id, child.on_behalf_of_user_id) == (REQUESTER, child_owner)
    assert (child.run_source, child.invoker_type) == ("SUBAGENT", "subagent")


async def test_usage_columns_refuse_a_run_without_requester_or_org() -> None:
    async with TestSession() as db:
        run = ConversationRun(
            conversation_id=uuid.uuid4(), user_id=REQUESTER, source="chat", status="queued"
        )
        db.add(run)
        await db.commit()
        partial = await db.scalar(
            select(ConversationRun)
            .where(ConversationRun.id == run.id)
            .options(load_only(ConversationRun.id, ConversationRun.user_id))
            .execution_options(populate_existing=True)
        )
    with pytest.raises(AttributionNotLoadedError, match="org_id"):
        usage_columns(partial)
