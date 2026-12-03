"""Publish real company policies and serialize a policy change ahead of a Room commit."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import httpx
from app.auth.password import hash_password
from app.authz import tuple_rows
from app.authz.client import open_client
from app.authz.tuples import tuples_for
from app.config import settings
from app.models.organization import (
    OrganizationMember,
    Tenant,
    TenantMember,
    TenantRoleGrant,
)
from app.models.user import User
from app.schemas.conversation_gate import (
    ConversationGateConfig,
    ConversationGateSettingsOut,
)
from room_http import checked, login
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from work_fixture_seed import _isolated_admin

if TYPE_CHECKING:
    from work_fixtures import WorkFixture

PolicyMode = Literal["off", "observe", "enforce", "block"]


async def _company_admin(fixture: WorkFixture) -> dict[str, str]:
    """Keep the Room owner, requester and outsider's existing authority intact."""
    user_id = uuid4()
    tenant, org = fixture.tenant_id, fixture.org_id
    password = token_urlsafe(24)
    email = f"room-policy-{user_id.hex}@example.org"
    now = datetime.now(UTC)
    engine = create_async_engine(_isolated_admin(fixture.api_base))
    try:
        async with async_sessionmaker(engine).begin() as db:
            db.add(
                User(
                    id=user_id,
                    email=email,
                    name="정책 검수자",
                    is_super_user=False,
                    hashed_password=await asyncio.to_thread(hash_password, password),
                    is_active=True,
                    email_verified_at=now,
                    last_active_org_id=org,
                )
            )
            await db.flush()
            db.add(TenantMember(tenant_id=tenant, user_id=user_id))
            await db.flush()
            db.add_all(
                [
                    OrganizationMember(tenant_id=tenant, org_id=org, user_id=user_id),
                    TenantRoleGrant(tenant_id=tenant, user_id=user_id, role="admin"),
                ]
            )
    finally:
        await engine.dispose()
    rows = (
        tuple_rows.TenantMemberRow(tenant, user_id),
        tuple_rows.OrgMemberRow(org, user_id),
        tuple_rows.TenantRoleRow(tenant, user_id, "admin"),
    )
    async with open_client(settings) as client:
        await client.write(
            [entry for row in rows for entry in tuples_for(row, now=now)]
        )
    return {"id": str(user_id), "email": email, "password": password}


@dataclass
class CompanyPolicies:
    client: httpx.AsyncClient
    path: str

    async def read(self) -> ConversationGateSettingsOut:
        response = await checked(self.client, "GET", self.path, 200)
        return ConversationGateSettingsOut.model_validate_json(response.content)

    async def save(self, config: ConversationGateConfig) -> str:
        current = await checked(self.client, "GET", self.path, 200)
        previous = ConversationGateSettingsOut.model_validate_json(current.content)
        saved = await checked(
            self.client,
            "PUT",
            self.path,
            200,
            json=config.model_dump(mode="json"),
            headers={"If-Match": current.headers["ETag"]},
        )
        result = ConversationGateSettingsOut.model_validate_json(saved.content)
        if (
            result.configured != config
            or result.policy_version == previous.policy_version
        ):
            raise AssertionError(
                "The policy update did not create the requested new revision"
            )
        for key in ("room_ingress", "room_output"):
            if result.effective[key] != config.web_mode:
                raise AssertionError(
                    f"The Room path {key} did not activate {config.web_mode}"
                )
        if (
            config.required_detector == "kr_model"
            and result.required_detector_ready is not True
        ):
            raise AssertionError("The configured Korean detector was not ready")
        return result.policy_version

    async def publish(self, mode: PolicyMode) -> str:
        strict = mode in ("enforce", "block")
        return await self.save(
            ConversationGateConfig(
                web_mode="enforce" if mode == "block" else mode,
                prohibit_original=strict,
                on_detection="block" if mode == "block" else "redact",
                required_detector="kr_model" if strict else "common",
                output_hold="complete" if strict else "progressive",
            )
        )


@asynccontextmanager
async def company_policies(fixture: WorkFixture) -> AsyncIterator[CompanyPolicies]:
    account = await _company_admin(fixture)
    async with httpx.AsyncClient(
        base_url=fixture.api_base, timeout=40, trust_env=False
    ) as client:
        await login(client, account, str(fixture.org_id))
        manager = CompanyPolicies(
            client, f"/api/tenants/{fixture.tenant_id}/guardrails/conversation-gate"
        )
        original = await manager.read()
        try:
            yield manager
        finally:
            await manager.save(original.configured)


async def _wait_tenant_lock(
    db: AsyncSession,
    blocker: int,
    lock_clause: str,
    request: asyncio.Future,
) -> int:
    # Do not print query text. A locked, parameterized SELECT can be identified by its
    # relation and lock clause. pg_blocking_pids handles both holders and queued waiters.
    query = text("""
        SELECT pid FROM pg_stat_activity
        WHERE datname = current_database() AND usename = current_user
          AND wait_event_type = 'Lock' AND :blocker = ANY(pg_blocking_pids(pid))
          AND query ILIKE '%FROM tenants%' AND query ILIKE :clause
    """)
    async with asyncio.timeout(15):
        while True:
            if request.done():
                await request
                raise AssertionError(
                    "The HTTP request finished before its tenant lock barrier"
                )
            # PostgreSQL can cache a statistics snapshot within the lock holder's transaction.
            await db.execute(text("SELECT pg_stat_clear_snapshot()"))
            found = (
                await db.scalars(query, {"blocker": blocker, "clause": lock_clause})
            ).all()
            if len(found) == 1:
                return found[0]
            if found:
                raise AssertionError(
                    "Multiple requests were waiting at this locked fixture tenant"
                )
            await asyncio.sleep(0.015)


async def policy_race(
    fixture: WorkFixture,
    policies: CompanyPolicies,
    submit: Callable[[], Awaitable[httpx.Response]],
) -> httpx.Response:
    """Run under redact, then publish block after inspection and before a first write."""
    before = (await policies.read()).configured
    if (before.web_mode, before.required_detector, before.on_detection) != (
        "enforce",
        "kr_model",
        "redact",
    ):
        raise ValueError("The race requires the active Schift redact policy")

    async def post() -> httpx.Response:
        return await submit()

    async with asyncio.TaskGroup() as tasks, fixture.db("manager") as holder:
        held = await holder.scalar(
            select(Tenant.id).where(Tenant.id == fixture.tenant_id).with_for_update()
        )
        if held != fixture.tenant_id:
            raise AssertionError(
                "The test client did not lock its own disposable company"
            )
        owner_pid = (await holder.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        publication = tasks.create_task(policies.publish("block"))
        writer_pid = await _wait_tenant_lock(
            holder, owner_pid, "%FOR UPDATE%", publication
        )
        contender = tasks.create_task(post())
        await _wait_tenant_lock(holder, writer_pid, "%FOR SHARE%", contender)
        await holder.commit()
    result = contender.result()
    if (
        result.status_code != 503
        or result.json().get("error", {}).get("code")
        != "CONVERSATION_GATE_STALE_POLICY"
    ):
        raise AssertionError(
            f"The write with a stale policy proof returned HTTP {result.status_code}"
        )
    return result
