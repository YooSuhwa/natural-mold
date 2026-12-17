"""Exercise both search entry points as an RLS role, with real run ownership and locks."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.chat_recovery import fence, receipts
from app.config import settings
from app.credentials.tenant_encryption import seal
from app.database import tenant_session
from app.models.credential import Credential
from app.models.execution_contract import CompanyCharge, Reservation
from app.models.organization import Organization, Tenant
from app.models.research_dispatch import ResearchAttempt
from app.models.research_search_usage import ResearchSearchUsage
from app.services import conversation_run_queue_service as queue
from app.services.agent_lifecycle_locks import ordered_lifecycle_lock_keys
from app.services.conversation_run_state import transition_run
from app.services.research_search_policy import SearchPolicyError
from app.services.search_credentials import reserve_dispatch, search_dispatch_scope
from app.tenancy.limit_usage import Subject
from app.tools.definitions import research_search, tavily_search
from app.tools.domain import ToolRunContext
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_execution_contract import seed_chat


async def start_search(engines, monkeypatch, mode):
    owner, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    monkeypatch.setattr(settings, "research_company_keys", True)
    sessions = async_sessionmaker(app, expire_on_commit=False)
    monkeypatch.setattr(fence, "async_session", sessions)
    monkeypatch.setattr("app.database.async_session", sessions)
    monkeypatch.setattr(settings, "research_tavily_enabled", mode != "stopped")
    async with AsyncSession(owner) as db:
        cid, aid = await seed_chat(db, ctx)
        subject = Subject(ctx.tenant_id, ctx.org_id, ctx.user_id, agent_id=aid)
        if mode in ("revoked", "other_org"):
            other = uuid4()
            db.add(Organization(id=other, tenant_id=ctx.tenant_id, name="other", slug=other.hex))
            selected, spare = uuid4(), uuid4()
            for key_id in (selected, spare):
                key = Credential(
                    id=key_id,
                    tenant_id=ctx.tenant_id,
                    scope="tenant",
                    is_system=True,
                    name=key_id.hex,
                    definition_key="tavily",
                    allowed_hosts=["api.tavily.com"],
                    status="revoked" if mode == "revoked" and key_id == selected else "active",
                )
                await seal(key, {"api_key": "synthetic"}, db=db)
                db.add(key)
            tenant = await db.get_one(Tenant, ctx.tenant_id)
            tenant.settings = {
                "credential_orgs": {
                    str(selected): [str(other if mode == "other_org" else ctx.org_id)],
                    str(spare): [str(ctx.org_id)],
                },
                "search_credentials": {
                    "tavily": {
                        "mode": "bound",
                        "credential_id": str(selected),
                        "unit_price": {"amount": "0.01", "currency": "USD"},
                    }
                },
            }
        elif mode == "disabled":
            tenant = await db.get_one(Tenant, ctx.tenant_id)
            tenant.settings = {"search_credentials": {"tavily": {"mode": "disabled"}}}
        provider = "searxng" if mode == "quota" else "tavily"
        org = await db.get_one(Organization, ctx.org_id)
        org.settings = {
            "research_search": {
                "providers": [provider],
                "searxng_endpoint": "https://search.example.com/search"
                if mode == "quota"
                else None,
                "monthly_attempt_limit": 1,
            }
        }
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        await queue.enqueue_input(
            db,
            conversation_id=cid,
            context=ctx,
            client_request_id="search",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "search"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        bound = await queue.claim_next_input(db, conversation_id=cid, context=ctx)
        assert bound
        await transition_run(db, bound.run, "running", worker_instance_id="worker")
        token = fence.claim_run_owner(bound.run, "worker")
        await db.commit()
        assert token.company_search
        return sessions, ctx, subject, token


async def test_search_waits_for_quota_writer_before_taking_agent_lock(engines, monkeypatch):
    """A parallel chat reader may still need the agent lock before it can release its share."""
    sessions, ctx, subject, token = await start_search(engines, monkeypatch, "quota")
    aid = subject.agent_id
    assert aid

    async with (
        tenant_session(ctx, maker=sessions) as reader,
        tenant_session(ctx, maker=sessions) as writer,
    ):
        await reader.scalar(
            select(Tenant).where(Tenant.id == ctx.tenant_id).with_for_update(read=True)
        )
        await reader.scalar(
            select(Organization).where(Organization.id == ctx.org_id).with_for_update(read=True)
        )
        pid = await writer.scalar(text("SELECT pg_backend_pid()"))
        call = receipts.ToolDispatch("search", "research_search", "f" * 64, True)
        with search_dispatch_scope(call):
            task = asyncio.create_task(
                reserve_dispatch(writer, token, subject, "searxng", {"query": "test"})
            )
            try:
                async with asyncio.timeout(5):
                    while not await reader.scalar(
                        text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
                    ):
                        if task.done():
                            await task
                            pytest.fail("search did not wait for the quota lock")
                        await asyncio.sleep(0.01)
                (lock,) = ordered_lifecycle_lock_keys([aid])
                available = await reader.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:a, :b)"),
                    {"a": lock.key1, "b": lock.key2},
                )
            finally:
                await reader.rollback()
                await task
            assert available, "waiting search blocks the agent lock needed by the reader"


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("missing", "search_not_configured"),
        ("disabled", "provider_disabled"),
        ("stopped", "provider_disabled"),
        ("other_org", "provider_disabled"),
        ("revoked", "search_not_configured"),
    ],
)
async def test_neither_search_tool_falls_back_to_another_key(engines, monkeypatch, mode, error):
    monkeypatch.setenv("TAVILY_API_KEY", "unused-environment-key")
    _, ctx, subject, token = await start_search(engines, monkeypatch, mode)

    async def forbid_http(request):
        pytest.fail("blocked search attempted HTTP")

    async with httpx.AsyncClient(event_hooks={"request": [forbid_http]}) as client:
        for tool in (research_search, tavily_search):
            call = receipts.ToolDispatch(tool.key, tool.key, "e" * 64, True)
            assert tool.runner
            with (
                fence.run_fence_scope(token),
                search_dispatch_scope(call),
                pytest.raises(SearchPolicyError, match=f"^{error}$"),
            ):
                await tool.runner(
                    ToolRunContext({"query": "Python asyncio documentation"}, None, client, subject)
                )
    async with AsyncSession(engines[0]) as admin:
        for table in (ResearchAttempt, ResearchSearchUsage, Reservation, CompanyCharge):
            assert await admin.scalar(select(table).where(table.tenant_id == ctx.tenant_id)) is None
