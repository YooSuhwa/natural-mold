"""The cleanup's checks never pair the rows of two tables, whether PostgreSQL runs a check
per wait or once for all waits (2-5 "정리").

PostgreSQL may run an EXISTS of the cleanup once for all waits (a hashed subplan): the
subquery then runs without the wait's own values and returns every row that meets the
rest of its conditions. Two tables tied to each other only through the wait then come
back as every pairing of their rows, in every 5-second cycle: each organization member
with each member of its company, each chat input with each web chat, each run with each
later run. Two tables joined inside one check are compared row by row when the plan joins
them in a nested loop, as it does on a database without statistics: each chat input with
each standard agent. Each test seeds a company where one such pairing is large, then runs
EXPLAIN ANALYZE of the statement ``cleanup_candidates`` runs for it and of the check job's
company selection: as planned, with every scan made so costly that one run of each
subplan beats a run per wait, and that again with nested loops for every join. A check
that reads one table, or keeps its tables tied to each other, reads at most a row per
row of one of them, so no node of a subplan may read (return, or drop by a filter or a
join filter) more than ten times as many rows as the largest table the statement reads.

A check run once for all waits also reads every row of its table that meets the rest of
its conditions, every company's, in every cycle however few waits there are. So no
subplan may run once for all waits, even where that is the cheapest plan, and with many
members, chats and inputs beside a few waits no node of a subplan may read more than ten
rows per wait.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, event, func, insert, select, table
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app import scheduler_tool_connection_waits as job
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.tool_connection_wait import ToolConnectionWait
from app.models.user import User
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services import tool_connection_wait_cleanup as cleanup
from tests.authz.organization_migration_fixture import async_organization_lab
from tests.integration.test_conversation_queue_concurrency import _postgres_session_factory

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]

_EVERY_SUBPLAN_ONCE = (
    "enable_seqscan = off",
    "enable_indexscan = off",
    "enable_bitmapscan = off",
    "enable_indexonlyscan = off",
    "enable_tidscan = off",
    "work_mem = '512MB'",
    "jit = off",
)
_NESTED_LOOPS = (*_EVERY_SUBPLAN_ONCE, "enable_hashjoin = off", "enable_mergejoin = off")
_SLACK = 10


@dataclass
class _Company:
    tenant_id: uuid.UUID = field(default_factory=uuid.uuid4)
    org_id: uuid.UUID = field(default_factory=uuid.uuid4)
    model_id: uuid.UUID = field(default_factory=uuid.uuid4)
    agent_id: uuid.UUID = field(default_factory=uuid.uuid4)
    users: list[uuid.UUID] = field(default_factory=list)
    chats: list[uuid.UUID] = field(default_factory=list)


def _input(company: _Company, chat: uuid.UUID, **values: Any) -> dict[str, Any]:
    row_id = uuid.uuid4()
    return {
        "id": row_id,
        "conversation_id": chat,
        "agent_id": company.agent_id,
        "user_id": company.users[0],
        "client_request_id": f"plan-{row_id.hex}",
        "source": "chat",
        "status": "pending",
        "position": 1,
        "input_payload": {"messages": []},
        **values,
    }


async def _seed(
    sessions: Sessions,
    *,
    members: int = 1,
    agents: int = 1,
    chats: int = 5,
    runs: int = 0,
    published: bool = False,
) -> _Company:
    """A company with ``members`` members of its organization, ``agents`` standard agents
    and ``chats`` web chats of the first member and agent with a pending chat input each.
    Without ``runs`` the first five inputs wait; with them the first chat has ``runs``
    failed runs and the input of the newest one waits for its retry."""
    company = _Company(users=[uuid.uuid4() for _ in range(members)])
    company.chats = [uuid.uuid4() for _ in range(chats)]
    owner, scope = company.users[0], {"org_id": company.org_id, "tenant_id": company.tenant_id}
    async with sessions() as db:
        db.add(
            Tenant(
                id=company.tenant_id,
                name="Plan check",
                slug=f"plan-{company.tenant_id.hex}",
                secrets_namespace=f"tenants/{company.tenant_id}",
                settings={WEB_PUBLISHED_KEY: True} if published else {},
            )
        )
        db.add(
            Model(
                id=company.model_id,
                provider="openai",
                model_name=f"plan-{company.model_id.hex}",
                display_name="Plan",
            )
        )
        await db.flush()
        db.add(
            Organization(id=company.org_id, tenant_id=company.tenant_id, name="Plan", slug="plan")
        )
        await db.flush()
        await db.execute(
            insert(User),
            [
                {"id": user, "email": f"plan-{user.hex}@test.local", "name": "Member"}
                for user in company.users
            ],
        )
        await db.execute(
            insert(TenantMember),
            [{"tenant_id": company.tenant_id, "user_id": user} for user in company.users],
        )
        await db.execute(
            insert(OrganizationMember), [{**scope, "user_id": user} for user in company.users]
        )
        db.add_all(
            Agent(
                id=agent_id,
                user_id=owner,
                name="Plan",
                system_prompt="x",
                model_id=company.model_id,
                **scope,
            )
            for agent_id in (company.agent_id, *(uuid.uuid4() for _ in range(agents - 1)))
        )
        await db.flush()
        await db.execute(
            insert(Conversation),
            [
                {
                    **scope,
                    "id": chat,
                    "agent_id": company.agent_id,
                    "user_id": owner,
                    "agent_name_snapshot": "Plan",
                    "title": "Plan",
                    "last_activity_at": datetime.now(UTC),
                }
                for chat in company.chats
            ],
        )
        inputs = [_input(company, chat) for chat in company.chats]
        wait = {
            **scope,
            "agent_id": company.agent_id,
            "user_id": owner,
            "requirements": [],
            "status": "waiting",
        }
        if runs:
            started = utc_now_naive() - timedelta(hours=1)
            run_ids = [uuid.uuid4() for _ in range(runs)]
            await db.execute(
                insert(ConversationRun),
                [
                    {
                        **scope,
                        "id": run_id,
                        "conversation_id": company.chats[0],
                        "agent_id": company.agent_id,
                        "user_id": owner,
                        "source": "chat",
                        "status": "failed",
                        "created_at": started + timedelta(seconds=index),
                    }
                    for index, run_id in enumerate(run_ids)
                ],
            )
            retried = _input(
                company, company.chats[0], run_id=run_ids[-1], status="failed", position=2
            )
            inputs.append(retried)
            waits = [
                {
                    **wait,
                    "conversation_id": company.chats[0],
                    "target_kind": "retry",
                    "input_id": retried["id"],
                    "source_run_id": run_ids[-1],
                }
            ]
        else:
            waits = [
                {
                    **wait,
                    "conversation_id": row["conversation_id"],
                    "target_kind": "input",
                    "input_id": row["id"],
                }
                for row in inputs[:5]
            ]
        await db.execute(insert(ConversationRunInput), inputs)
        await db.execute(insert(ToolConnectionWait), waits)
        await db.commit()
    return company


async def _remove(sessions: Sessions, company: _Company) -> None:
    tenant_id = company.tenant_id
    async with sessions() as db:
        await db.execute(
            delete(ToolConnectionWait).where(ToolConnectionWait.tenant_id == tenant_id)
        )
        await db.execute(
            delete(ConversationRunInput).where(
                ConversationRunInput.conversation_id.in_(company.chats)
            )
        )
        await db.execute(delete(ConversationRun).where(ConversationRun.tenant_id == tenant_id))
        await db.execute(delete(Conversation).where(Conversation.tenant_id == tenant_id))
        await db.execute(delete(Agent).where(Agent.tenant_id == tenant_id))
        await db.execute(
            delete(OrganizationMember).where(OrganizationMember.tenant_id == tenant_id)
        )
        await db.execute(delete(TenantMember).where(TenantMember.tenant_id == tenant_id))
        await db.execute(delete(Organization).where(Organization.id == company.org_id))
        await db.execute(delete(User).where(User.id.in_(company.users)))
        await db.execute(delete(Tenant).where(Tenant.id == tenant_id))
        await db.execute(delete(Model).where(Model.id == company.model_id))
        await db.commit()


async def _statement(engine: AsyncEngine, call: Callable[[], Awaitable[object]]) -> tuple[str, Any]:
    """The select of the waits that ``call`` sends to the driver."""
    seen: list[tuple[str, Any]] = []

    def capture(
        _conn: Any, _cursor: Any, statement: str, parameters: Any, _context: Any, _many: bool
    ) -> None:
        if statement.lstrip().upper().startswith("SELECT") and "tool_connection_waits" in statement:
            seen.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await call()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert len(seen) == 1
    return seen[0]


def _nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


def _subplan_nodes(node: dict[str, Any], inside: bool = False) -> Iterator[dict[str, Any]]:
    """Every node of every subplan, the subplan's own top node included."""
    inside = inside or node.get("Parent Relationship") == "SubPlan"
    if inside:
        yield node
    for child in node.get("Plans", []):
        yield from _subplan_nodes(child, inside)


def _rows_read(node: dict[str, Any]) -> float:
    """The rows a node returned or dropped by a filter or a join filter, in all its runs
    (EXPLAIN gives each count per run)."""
    per_run = (
        node["Actual Rows"]
        + node.get("Rows Removed by Filter", 0)
        + node.get("Rows Removed by Join Filter", 0)
    )
    return per_run * node["Actual Loops"]


async def _plan(
    sessions: Sessions, statement: str, parameters: Any, settings: tuple[str, ...]
) -> dict[str, Any]:
    async with sessions() as db:
        connection = await db.connection()
        for setting in settings:
            await connection.exec_driver_sql(f"SET LOCAL {setting}")
        raw = (
            await connection.exec_driver_sql(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
            )
        ).scalar_one()
        await db.rollback()
    return (raw if isinstance(raw, list) else json.loads(raw))[0]["Plan"]


async def _largest_table(sessions: Sessions, plan: dict[str, Any]) -> int:
    names = {node["Relation Name"] for node in _nodes(plan) if "Relation Name" in node}
    async with sessions() as db:
        counts = [await db.scalar(select(func.count()).select_from(table(name))) for name in names]
    return max(count or 0 for count in counts)


async def _waits(sessions: Sessions, _: dict[str, Any]) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(ToolConnectionWait)) or 0


async def _assert_no_pairing(
    monkeypatch: pytest.MonkeyPatch,
    *,
    per: Callable[[Sessions, dict[str, Any]], Awaitable[int]] = _largest_table,
    **seed: Any,
) -> None:
    sessions, engine = _postgres_session_factory()
    monkeypatch.setattr(job, "async_session", sessions)
    try:
        company = await _seed(sessions, **seed)
        try:
            await _assert_plans(sessions, engine, company, per)
        finally:
            await _remove(sessions, company)
    finally:
        await engine.dispose()


async def _assert_plans(
    sessions: Sessions,
    engine: AsyncEngine,
    company: _Company,
    per: Callable[[Sessions, dict[str, Any]], Awaitable[int]],
) -> None:
    async def candidates() -> None:
        async with sessions() as db:
            await cleanup.cleanup_candidates(db, company.tenant_id)

    async def companies() -> None:
        await job._due_tenant_ids(None)

    modes = (
        ("as planned", ()),
        ("every subplan once", _EVERY_SUBPLAN_ONCE),
        ("every subplan once with nested loops", _NESTED_LOOPS),
    )
    pairings: list[str] = []
    for name, call in (("cleanup_candidates", candidates), ("_due_tenant_ids", companies)):
        statement, parameters = await _statement(engine, call)
        for mode, settings in modes:
            plan = await _plan(sessions, statement, parameters, settings)
            assert "hashed SubPlan" not in json.dumps(plan), f"{name} {mode}: a subplan ran once"
            bound = _SLACK * await per(sessions, plan)
            pairings += [
                f"{name} {mode}: {node['Node Type']} on {node.get('Relation Name')} "
                f"read {_rows_read(node):.0f} rows "
                f"(bound {bound})"
                for node in _subplan_nodes(plan)
                if _rows_read(node) > bound
            ]
    assert not pairings, "\n".join(pairings)


@pytest.mark.asyncio
async def test_the_actor_check_does_not_pair_the_members_of_a_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five waits in a company of 500 members: pairing every organization member with
    every company member would return 250,000 rows from this company alone."""
    await _assert_no_pairing(monkeypatch, members=500)


@pytest.mark.asyncio
async def test_the_web_chat_check_does_not_pair_chat_inputs_with_web_chats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five waits in a published company with 400 web chats and a chat input in each:
    pairing every chat input with every web chat would return 160,000 rows from this
    company alone."""
    await _assert_no_pairing(monkeypatch, chats=400, published=True)


@pytest.mark.asyncio
async def test_the_web_chat_check_does_not_pair_chat_inputs_with_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five waits in a published company with 400 standard agents and 400 web chats with a
    chat input each: comparing every chat input with every agent would read 160,000 rows
    from this company alone."""
    await _assert_no_pairing(monkeypatch, agents=400, chats=400, published=True)


@pytest.mark.asyncio
async def test_the_run_order_check_does_not_pair_the_runs_of_a_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A retry wait in a chat of 600 failed runs: pairing every run with every later run
    would return 179,700 rows from these runs alone."""
    await _assert_no_pairing(monkeypatch, chats=1, runs=600)


@pytest.mark.asyncio
async def test_a_cycle_reads_a_few_rows_per_wait_however_many_rows_the_companies_have(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five waits in a published company with 2,000 members and 2,000 web chats with a chat
    input each: a check run once for all waits would read 2,000 users, members, chats or
    inputs in every cycle; run per wait, each reads a few rows of each wait's own.

    The company has a database to itself. PostgreSQL reads a small table whole when that
    costs less than its index, so the rows other tests leave would count for every wait, and
    it plans with the statistics of those rows until autovacuum looks again."""
    async with async_organization_lab(at_head=True) as lab:
        database = lab.engine.url.render_as_string(hide_password=False)
        monkeypatch.setenv("INTEGRATION_DATABASE_URL", database)
        await _assert_no_pairing(monkeypatch, per=_waits, members=2000, chats=2000, published=True)
