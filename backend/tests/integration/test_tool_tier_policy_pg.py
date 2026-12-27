"""Concurrent edits of a policy and of a tool, and grant constraints, on PostgreSQL."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.approvals.registrations import fingerprint
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.mcp import review
from app.models.audit_event import AuditEvent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.resource_policy import ResourcePolicy
from app.models.tool import Tool
from app.services import mcp_service, tool_service
from app.tools.tier_hold import held
from app.tools.tiers import builtin_tier, tool_tier
from tests.authz.tenant_members_native_fixture import (
    NativeSessions,
    login,
    native_clients,
    seed_admin_race,
)
from tests.authz.tenant_members_native_fixture import (
    tenant_member_native_sessions as tenant_member_native_sessions,
)


async def test_only_one_admin_can_change_a_policy_from_the_same_version(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    policies = f"/api/tenants/{company.tenant_id}/guardrails/tool-policies"
    key = "builtin:execute"
    async with native_clients(sessions) as clients:
        csrf = [
            await login(client, actor)
            for client, actor in zip(clients, company.actors, strict=True)
        ]
        versions = [(await client.get(policies)).headers["etag"] for client in clients]
        assert versions[0] == versions[1]
        payloads = [
            {
                "preapprove_tier3": True,
                "tool_fingerprint": builtin_tier("execute").tool_fingerprint,
            },
            {"enabled": False},
        ]
        results = await asyncio.gather(
            *(
                client.put(
                    f"{policies}/{key}",
                    headers={"X-CSRF-Token": csrf[i], "If-Match": versions[i]},
                    json=payloads[i],
                )
                for i, client in enumerate(clients)
            )
        )
        assert sorted(result.status_code for result in results) == [200, 409], [
            result.text for result in results
        ]
        accepted = next(i for i, result in enumerate(results) if result.status_code == 200)
        denied = results[1 - accepted]
        assert denied.json()["error"]["code"] == "stale_version"
        latest = await clients[0].get(policies)
        assert latest.headers["etag"] != versions[0]
        [policy] = latest.json()["policies"]
        assert policy["preapprove_tier3"] == (accepted == 0)
        assert policy["enabled"] == (None if accepted == 0 else False)
    async with sessions.observer() as db:
        events = await db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == company.tenant_id,
                AuditEvent.target_id == key,
                AuditEvent.action == "resource_policy.updated",
            )
        )
        assert events.one().actor_user_id == company.actors[accepted].id


@pytest.mark.parametrize(
    ("resource", "fingerprint"),
    [
        ("builtin:execute_in_skill", "a" * 64),
        ("mcp_server:group", "b" * 64),
        ("builtin:execute", None),
    ],
)
async def test_preapproval_requires_one_tool_and_a_fingerprint(
    tenant_member_native_sessions: NativeSessions,
    resource: str,
    fingerprint: str | None,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    async with sessions.observer() as db:
        db.add(
            ResourcePolicy(
                tenant_id=company.tenant_id,
                resource_key=resource,
                preapprove_tier3=True,
                preapproved_fingerprint=fingerprint,
            )
        )
        with pytest.raises(IntegrityError, match="ck_resource_policies_preapprove_tool"):
            await db.flush()


async def test_two_edits_at_once_keep_the_tier_of_a_tool(
    tenant_member_native_sessions: NativeSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    actor, org_id = company.actors[0], company.organization_ids[0]
    tool = Tool(
        tenant_id=company.tenant_id,
        org_id=org_id,
        user_id=actor.id,
        definition_key="http_request",
        name="송금 실행",
        description="주문을 삭제합니다",
        parameters={},
    )
    async with sessions.observer() as db:
        db.add(tool)
        await db.commit()
    assert tool_tier(tool).effective_tier == 3
    load, both = tool_service.load_owned, asyncio.Barrier(2)

    async def load_together(*args: Any, **kwargs: Any) -> Tool:
        row = await load(*args, **kwargs)
        await both.wait()
        return row

    monkeypatch.setattr(tool_service, "load_owned", load_together)
    edits = [{"name": "업무 처리"}, {"description": "주문을 정리합니다"}]
    try:
        async with native_clients(sessions) as clients:
            headers = [{"X-CSRF-Token": await login(client, actor)} for client in clients]
            for client in clients:
                client.cookies.set(ACTIVE_ORG_COOKIE, str(org_id))
            replies = await asyncio.gather(
                *(
                    client.patch(f"/api/tools/{tool.id}", json=edit, headers=header)
                    for client, edit, header in zip(clients, edits, headers, strict=True)
                )
            )
        assert [reply.status_code for reply in replies] == [200, 200], [r.text for r in replies]
        async with sessions.observer() as db:
            saved = await db.get_one(Tool, tool.id)
        assert (saved.name, saved.description) == ("업무 처리", "주문을 정리합니다")
        assert tool_tier(saved).effective_tier == 3
    finally:
        async with sessions.observer() as db:
            await db.execute(delete(Tool).where(Tool.id == tool.id))
            await db.commit()


async def test_a_tool_is_held_while_its_new_definition_is_approved(
    tenant_member_native_sessions: NativeSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tier an administrator raises in the meantime would be written over."""
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    actor, org_id = company.actors[0], company.organization_ids[0]
    server = McpServer(
        tenant_id=company.tenant_id,
        org_id=org_id,
        user_id=actor.id,
        name="orders",
        transport="streamable_http",
        url="https://mcp.example.test/rpc",
    )
    server.registration_fingerprint = fingerprint(server)
    tool = McpTool(name="orders", description="download all orders", review_state="approved")
    descriptor = {"name": tool.name, "description": "", "input_schema": {}, "annotations": {}}
    review.observe([tool], [descriptor], server.url)
    async with sessions.observer() as db:
        db.add(server)
        await db.flush()
        tool.server_id = server.id
        db.add(tool)
        await db.commit()
    audit = mcp_service.record_server_audit

    async def audit_while_another_wants_the_tool(*args: Any, **kwargs: Any) -> None:
        wanted = select(McpTool.id).where(McpTool.id == tool.id).with_for_update(nowait=True)
        async with sessions.observer() as db:
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await db.execute(wanted)
        await audit(*args, **kwargs)

    monkeypatch.setattr(mcp_service, "record_server_audit", audit_while_another_wants_the_tool)
    try:
        async with native_clients(sessions) as (client, _):
            headers = {"X-CSRF-Token": await login(client, actor)}
            client.cookies.set(ACTIVE_ORG_COOKIE, str(org_id))
            answered = await client.post(
                f"/api/mcp-servers/{server.id}/tools/{tool.id}/review",
                json={"decision": "approve", "fingerprint": tool.pending_fingerprint},
                headers=headers,
            )
        assert answered.status_code == 200, answered.text
    finally:
        async with sessions.observer() as db:
            await db.execute(delete(McpTool).where(McpTool.id == tool.id))
            await db.execute(delete(McpServer).where(McpServer.id == server.id))
            await db.commit()


async def test_an_agent_can_take_a_tool_while_someone_edits_it(
    tenant_member_native_sessions: NativeSessions,
) -> None:
    sessions = tenant_member_native_sessions
    company = await seed_admin_race(sessions)
    actor, org_id = company.actors[0], company.organization_ids[0]
    tool = Tool(
        tenant_id=company.tenant_id,
        org_id=org_id,
        user_id=actor.id,
        definition_key="http_request",
        name="주문 확인",
        parameters={},
    )
    async with sessions.observer() as db:
        db.add(tool)
        await db.commit()
    try:
        async with sessions.observer() as editing, sessions.observer() as saving:
            assert await editing.scalar(held(select(Tool).where(Tool.id == tool.id)))
            await saving.execute(text("SET LOCAL lock_timeout = '5s'"))
            same = select(Tool.id).where(Tool.id == tool.id)
            assert await saving.scalar(same.with_for_update(read=True, key_share=True)) == tool.id
    finally:
        async with sessions.observer() as db:
            await db.execute(delete(Tool).where(Tool.id == tool.id))
            await db.commit()
