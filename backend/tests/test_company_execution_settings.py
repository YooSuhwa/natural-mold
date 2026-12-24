from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import RuntimePolicyV1, runtime_policy_to_json
from app.exceptions import ValidationError
from app.models.organization import Tenant
from app.schemas.company_execution import CompanyRuntimeSettings
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.company_execution_settings import (
    company_resolved_policy,
    validate_agent_capabilities,
)
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, make_admin
from tests.authz.execution_gateway_testkit import seed_graph
from tests.authz.unit_scope_fixture import TEST_TENANT_ID


async def test_company_policy_is_applied_when_first_snapshot_is_frozen(db: AsyncSession) -> None:
    graph = await seed_graph(db, conversations=2)
    target = ConversationPolicyTarget(graph.conversation_ids[0], graph.context)
    tenant = await db.get_one(Tenant, graph.context.tenant_id)
    tenant.settings = {"runtime_capabilities": {"artifact_write": "opt_in", "todo": "disabled"}}
    await db.flush()
    _, _, first = await ensure_conversation_runtime_policy(db, target)
    assert first.effective.filesystem.mode == "inspect" and not first.effective.todo.enabled
    with pytest.raises(ValidationError):
        await validate_agent_capabilities(db, tenant.id, RuntimePolicyV1(version=1))
    tenant.settings = {}
    await db.flush()
    assert (await ensure_conversation_runtime_policy(db, target))[2] == first
    _, _, fresh = await ensure_conversation_runtime_policy(
        db, ConversationPolicyTarget(graph.conversation_ids[1], graph.context)
    )
    assert fresh.effective.filesystem.mode == "artifact_write" and fresh.effective.todo.enabled


async def test_company_limits_leave_the_agents_goal_switch_alone(db: AsyncSession) -> None:
    goals_off = RuntimePolicyV1.model_validate({"version": 1, "goals": {"enabled": False}})
    limits = CompanyRuntimeSettings(todo="disabled")
    limited = company_resolved_policy(runtime_policy_to_json(goals_off), limits).effective
    assert not limited.goals_allowed and not limited.todo.enabled

    graph = await seed_graph(db)
    await validate_agent_capabilities(db, graph.context.tenant_id, goals_off)


async def test_admin_sets_operational_values_and_preserves_other_schedule_options(
    db: AsyncSession, test_app: FastAPI, client: AsyncClient
) -> None:
    await seed_scope(db)
    await make_admin(db)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, "schedules": {"other": True}}
    await db.commit()
    url = f"{TENANT}/policies"
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        before = await client.get(url)
        assert before.status_code == 200
        requested = {
            **before.json()["execution"],
            "timezone": "Europe/Paris",
            "schedules_max_per_user": 3,
            "registration_policy": "invite_only",
        }
        for zone, code in [("unknown-zone", 422), ("Europe/Paris", 200)]:
            response = await client.put(
                url,
                json={
                    "marketplace_tenant_publish": "approval",
                    "execution": {**requested, "timezone": zone},
                },
                headers={"If-Match": before.headers["ETag"]},
            )
            assert response.status_code == code, response.text
        assert (await client.get(url)).json()["execution"] == requested
        partial = await client.put(
            url,
            json={
                "marketplace_tenant_publish": "approval",
                "execution": {"runtime": {"todo": "disabled"}},
            },
            headers={"If-Match": response.headers["ETag"]},
        )
        assert partial.status_code == 200
        assert partial.json()["execution"] == {
            **requested,
            "runtime": {**requested["runtime"], "todo": "disabled"},
        }
        await db.refresh(tenant)
        assert tenant.settings["schedules"] == {"other": True, "max_per_user": 3}


async def test_skill_defaults_and_explicit_legacy_switch(db, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.config import settings
    from app.models.conversation import Conversation
    from app.services.company_execution_settings import (
        execution_settings,
        skill_mode,
        store_execution_settings,
    )

    graph = await seed_graph(db, conversations=2)
    tenant = await db.get_one(Tenant, graph.context.tenant_id)
    old = await db.get_one(Conversation, graph.conversation_ids[0])
    fresh = await db.get_one(Conversation, graph.conversation_ids[1])
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    assert execution_settings(tenant).runtime.skill_approvals == "verified"
    assert skill_mode(tenant, old) == "enforce"
    for mode in ("compare", "legacy"):
        monkeypatch.setattr(settings, "skill_policy_mode", mode)
        assert skill_mode(tenant, old) == mode
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    tenant.settings = {"runtime_capabilities": {"skill_approvals": "legacy"}}
    assert skill_mode(tenant, old) == "legacy"
    values = execution_settings(tenant)
    edited = values.model_copy(
        update={"runtime": values.runtime.model_copy(update={"skill_approvals": "verified"})}
    )
    store_execution_settings(tenant, edited)
    assert skill_mode(tenant, old) == "legacy"
    fresh.created_at = datetime.now(UTC) + timedelta(seconds=1)
    assert skill_mode(tenant, fresh) == "enforce"
    store_execution_settings(tenant, values)
    assert skill_mode(tenant, fresh) == "legacy"
