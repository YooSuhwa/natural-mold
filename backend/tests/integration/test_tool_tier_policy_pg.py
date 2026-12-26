"""Concurrent ETag updates of the same policy and grant constraints on PostgreSQL."""

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.audit_event import AuditEvent
from app.models.resource_policy import ResourcePolicy
from app.tools.tiers import builtin_tier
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
