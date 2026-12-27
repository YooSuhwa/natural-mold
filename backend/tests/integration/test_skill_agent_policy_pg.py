import asyncio
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.organization import TenantMember, TenantRoleGrant
from app.models.user import User
from app.routers.tenant_guardrails import update_intake_policy
from app.services import skill_agent_policy_admin
from app.services.guardrails_admin import CompanyMutation
from app.services.tenants.versioning import etag
from app.skills.intake import agent_policy, policy
from app.tenancy.admin_context import TenantAdminTarget, load_tenant_admin_context
from tests.integration import test_execution_contract as s0

isolated_urls = s0.isolated_urls
pg_engines = s0.engines


@pytest.mark.parametrize("first", ["intake", "agent", "revocation"])
async def test_company_lock_serializes_sibling_settings_and_refreshes_authority(
    pg_engines, monkeypatch, first
):
    owner, app = pg_engines
    tenant_id, user_id = uuid4(), uuid4()
    actor = CurrentUser(id=user_id, name="Editor", email=f"{user_id}@example.test")
    async with AsyncSession(owner) as db:
        await s0.seed_company(db, tenant_id)
        db.add(User(id=actor.id, name=actor.name, email=actor.email))
        await db.flush()
        db.add(TenantMember(user_id=actor.id, tenant_id=tenant_id))
        db.add(TenantRoleGrant(user_id=actor.id, tenant_id=tenant_id, role="admin"))
        await db.commit()

    monkeypatch.setattr(settings, "db_rls_enabled", True)
    request = Request({"type": "http", "method": "PUT", "headers": []})
    target = TenantAdminTarget(tenant_id)
    lock = TenantAdminTarget(tenant_id, permission="can_manage_tenant")

    async def save(db, context, name, version):
        if name == "intake":
            await update_intake_policy(policy.Policy(scripts="review"), db, context, version, None)
        elif name == "agent":
            mutation = CompanyMutation(db, request, actor, version)
            await skill_agent_policy_admin.update(mutation, context, False)
        else:
            await db.execute(
                delete(TenantRoleGrant).where(
                    TenantRoleGrant.tenant_id == tenant_id, TenantRoleGrant.user_id == actor.id
                )
            )
            await db.commit()

    second = "intake" if first == "agent" else "agent"
    async with AsyncSession(app) as holder, AsyncSession(app) as waiting:
        stale = await load_tenant_admin_context(waiting, actor, target)
        version = etag(stale.tenant.updated_at)
        pid = await waiting.scalar(text("SELECT pg_backend_pid()"))
        current = await load_tenant_admin_context(holder, actor, lock)

        async def competing_save():
            with pytest.raises(AppError) as denied:
                await save(waiting, stale, second, version)
            await waiting.rollback()
            return denied.value.code

        async with asyncio.timeout(30), asyncio.TaskGroup() as group:
            contender = group.create_task(competing_save())
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await holder.scalar(blocked, {"pid": pid}):
                assert not contender.done(), "a company update skipped the tenant lock"
            await save(holder, current, first, version)

        fresh = await load_tenant_admin_context(waiting, actor, target)
        if first == "revocation":
            assert contender.result() == "permission_required"
            assert agent_policy.SETTING not in fresh.tenant.settings
            return
        assert contender.result() == "stale_version"
        await save(waiting, fresh, second, etag(fresh.tenant.updated_at))
        saved = (await load_tenant_admin_context(waiting, actor, target)).tenant
        assert policy.Policy.model_validate(saved.settings["skill_intake"]).scripts == "review"
        assert agent_policy.read(saved.settings) == agent_policy.AgentPolicy(False, 1)
        latest = etag(saved.updated_at)
        await save(waiting, fresh, "agent", latest)
        repeated = (await load_tenant_admin_context(waiting, actor, target)).tenant
        assert etag(repeated.updated_at) == latest
        assert agent_policy.read(repeated.settings) == agent_policy.AgentPolicy(False, 1)
