"""The stream reader's grant check against the full authorization it stands in for.

A reader that passes on stored frames checks the key before every batch. The check asks
what ``authorize_deployment`` and ``require_deployment_scope`` decide without loading the
key's deployments and agents. Each case names the refusal both must give: the two are
compared to that expectation, never to each other.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api.access import (
    authorize_deployment,
    require_deployment_scope,
    require_stream_grant,
)
from app.agent_api.dependencies import ApiKeyPrincipal
from app.agent_api.service import utc_now_naive
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_api import AgentApiKey, AgentApiKeyDeployment, AgentDeployment
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.user import User
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.sqlite_test_engine import engine
from tests.test_agent_runtime_public_api import (
    _seed_deployed_agent_with_key as seed_deployed_agent_with_key,
)

pytestmark = pytest.mark.anyio
Change = Callable[[AsyncSession, AgentApiKey, AgentDeployment], Awaitable[None]]


async def _principal(key: AgentApiKey) -> ApiKeyPrincipal:
    return ApiKeyPrincipal(key=key, user_id=key.user_id, context=unit_context(TEST_USER_ID))


async def _full(db: AsyncSession, principal: ApiKeyPrincipal, deployment: AgentDeployment) -> None:
    access = await authorize_deployment(db, principal, deployment.id)
    require_deployment_scope(access.principal, access.deployment, "stream")


async def _refusal(check: Callable[[AsyncSession], Awaitable[None]]) -> str | None:
    async with TestSession() as db:
        try:
            await check(db)
        except AppError as error:
            return error.code
    return None


async def _revoke(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    stored = await db.get(AgentApiKey, key.id)
    assert stored is not None
    stored.revoked_at = utc_now_naive()


async def _expire(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    stored = await db.get(AgentApiKey, key.id)
    assert stored is not None
    stored.expires_at = utc_now_naive() - timedelta(seconds=1)


async def _drop_scope(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    stored = await db.get(AgentApiKey, key.id)
    assert stored is not None
    stored.scopes = ["invoke", "read"]


async def _unlink(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    await db.execute(
        delete(AgentApiKeyDeployment).where(AgentApiKeyDeployment.api_key_id == key.id)
    )


async def _pause(db: AsyncSession, _: AgentApiKey, deployment: AgentDeployment) -> None:
    stored = await db.get(AgentDeployment, deployment.id)
    assert stored is not None
    stored.status = "paused"


async def _no_streaming(db: AsyncSession, _: AgentApiKey, deployment: AgentDeployment) -> None:
    stored = await db.get(AgentDeployment, deployment.id)
    assert stored is not None
    stored.allow_streaming = False


async def _deactivate_owner(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    owner = await db.get(User, key.user_id)
    assert owner is not None
    owner.is_active = False


async def _suspend_org_membership(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    member = await db.get(OrganizationMember, (key.org_id, key.user_id))
    assert member is not None
    member.status = "suspended"


async def _suspend_company_membership(
    db: AsyncSession, key: AgentApiKey, _: AgentDeployment
) -> None:
    member = await db.get(TenantMember, (key.tenant_id, key.user_id))
    assert member is not None
    member.status = "suspended"


async def _archive_org(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    organization = await db.get(Organization, key.org_id)
    assert organization is not None
    organization.status, organization.archived_at = "archived", utc_now_naive()


async def _suspend_company(db: AsyncSession, key: AgentApiKey, _: AgentDeployment) -> None:
    tenant = await db.get(Tenant, key.tenant_id)
    assert tenant is not None
    tenant.status = "suspended"


async def _move_agent(db: AsyncSession, _: AgentApiKey, deployment: AgentDeployment) -> None:
    """The deployed agent left the key's scope (another owner in the same organization)."""
    other = User(email="other@test.com", name="Other", hashed_password="h", is_active=True)
    db.add(other)
    await db.flush()
    agent = await db.get(Agent, deployment.agent_id)
    assert agent is not None
    agent.user_id = other.id


CASES: list[tuple[str, Change, str]] = [
    ("revoked key", _revoke, "AGENT_API_KEY_REVOKED"),
    ("expired key", _expire, "AGENT_API_KEY_EXPIRED"),
    ("stream scope removed", _drop_scope, "AGENT_API_SCOPE_REQUIRED"),
    ("deployment link removed", _unlink, "AGENT_DEPLOYMENT_NOT_FOUND"),
    ("deployment paused", _pause, "AGENT_DEPLOYMENT_NOT_FOUND"),
    ("streaming disabled", _no_streaming, "AGENT_API_STREAM_DISABLED"),
    ("owner deactivated", _deactivate_owner, "AGENT_API_KEY_INVALID"),
    ("organization membership suspended", _suspend_org_membership, "AGENT_API_KEY_INVALID"),
    ("company membership suspended", _suspend_company_membership, "AGENT_API_KEY_INVALID"),
    ("organization archived", _archive_org, "AGENT_API_KEY_INVALID"),
    ("company suspended", _suspend_company, "AGENT_API_KEY_INVALID"),
    ("agent left the key's scope", _move_agent, "AGENT_API_KEY_INVALID"),
]


@pytest.mark.parametrize(
    ("change", "code"), [case[1:] for case in CASES], ids=[c[0] for c in CASES]
)
async def test_the_reader_refuses_what_the_full_authorization_refuses(
    db: AsyncSession, change: Change, code: str
) -> None:
    _agent, deployment, key, _cleartext = await seed_deployed_agent_with_key(db)
    principal = await _principal(key)

    assert await _refusal(lambda s: _full(s, principal, deployment)) is None
    assert await _refusal(lambda s: require_stream_grant(s, principal, deployment.id)) is None

    async with TestSession() as tx:
        await change(tx, key, deployment)
        await tx.commit()

    assert await _refusal(lambda s: _full(s, principal, deployment)) == code
    assert await _refusal(lambda s: require_stream_grant(s, principal, deployment.id)) == code


async def test_a_key_for_every_deployment_needs_no_link(db: AsyncSession) -> None:
    _agent, deployment, key, _cleartext = await seed_deployed_agent_with_key(
        db, allow_all_deployments=True
    )
    principal = await _principal(key)

    assert await _refusal(lambda s: require_stream_grant(s, principal, deployment.id)) is None


async def test_a_key_of_another_owner_is_refused(db: AsyncSession) -> None:
    _agent, deployment, key, _cleartext = await seed_deployed_agent_with_key(db)
    principal = await _principal(key)
    async with TestSession() as tx:
        other = User(email="other@test.com", name="Other", hashed_password="h", is_active=True)
        tx.add(other)
        await tx.flush()
        stored = await tx.get(AgentApiKey, key.id)
        assert stored is not None
        stored.user_id = other.id
        await tx.commit()

    assert await _refusal(lambda s: _full(s, principal, deployment)) == "AGENT_API_KEY_INVALID"
    assert (
        await _refusal(lambda s: require_stream_grant(s, principal, deployment.id))
        == "AGENT_API_KEY_INVALID"
    )


async def test_the_reader_check_takes_one_snapshot(db: AsyncSession) -> None:
    """It runs before every delivered batch: the cost is the point of having it."""
    _agent, deployment, key, _cleartext = await seed_deployed_agent_with_key(db)
    principal = await _principal(key)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    async with TestSession() as session:
        event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            await require_stream_grant(session, principal, deployment.id)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert len(statements) == 1, statements
