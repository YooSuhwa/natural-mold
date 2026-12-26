from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.exceptions import AppError
from app.models.organization import Tenant
from app.skills.intake import agent_policy
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.conftest import override_get_current_user


@pytest.mark.parametrize(
    "stored",
    [
        None,
        False,
        {},
        {"enabled": True},
        {"enabled": 1, "revision": 0},
        {"enabled": "true", "revision": 0},
        {"enabled": True, "revision": -1},
        {"enabled": True, "revision": False},
        {"enabled": True, "revision": 3.0},
        {"enabled": True, "revision": 1, "mode": "off"},
    ],
)
def test_invalid_setting_only_disables_agent_evaluation(stored):
    policy = agent_policy.read({agent_policy.SETTING: stored})
    assert policy.invalid and not policy.enabled


async def test_recheck_reads_current_company_and_ignores_cached_tenant(db):
    ctx = await ensure_unit_scope(db, await override_get_current_user())
    await db.commit()
    tenant = await db.get_one(Tenant, ctx.tenant_id)
    assert await agent_policy.require_enabled(db, ctx) == 0
    for other in (replace(ctx, tenant_id=uuid4()), replace(ctx, org_id=uuid4())):
        with pytest.raises(AppError, match="실제 실행 평가"):
            await agent_policy.require_enabled(db, other)

    async def change(value):
        await db.execute(
            update(Tenant)
            .where(Tenant.id == ctx.tenant_id)
            .values(settings={**tenant.settings, agent_policy.SETTING: value})
            .execution_options(synchronize_session=False)
        )

    for value in ({"enabled": False, "revision": 1}, {"enabled": "yes", "revision": 1}):
        await change(value)
        with pytest.raises(AppError) as stopped:
            await agent_policy.require_enabled(db, ctx)
        assert stopped.value.code == "agent_evaluation_disabled"
        assert stopped.value.status == 409
    await change({"enabled": True, "revision": 2})
    assert await agent_policy.require_enabled(db, ctx) == 2
