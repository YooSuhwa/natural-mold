"""A call outside a run counts against the minute only once it may be sent."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.resource_policy import ResourcePolicy, ToolCallWindow
from app.tool_gateway.contracts import PreparedCall, ToolCallContext, ToolResult
from app.tool_gateway.executors.builtin import BuiltinExecutor
from app.tool_gateway.executors.common import descriptor
from app.tool_gateway.gateway import Gateway
from app.tools.risk import builtin_tool_risk
from tests.authz.d04_support import seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions")

KEY = "builtin:web_search"


@pytest.mark.parametrize("app", [False, True], ids=["settings", "mcp-app"])
async def test_a_call_that_has_to_ask_first_leaves_the_minute_to_others(
    db: AsyncSession, app: bool
) -> None:
    await seed_scope(db)
    policy = ResourcePolicy(
        tenant_id=TEST_TENANT_ID, resource_key=KEY, max_calls_per_minute=1, default_mode="always"
    )
    db.add(policy)
    await db.commit()
    sent: list[int] = []

    async def send() -> str:
        sent.append(1)
        return "ok"

    spec = descriptor(
        "builtin",
        key=KEY,
        name="web_search",
        source=KEY,
        description="검색",
        schema={"type": "object"},
        risk=builtin_tool_risk(KEY),
    )

    async def call() -> ToolResult:
        gateway = Gateway(BuiltinExecutor(spec, send), timeout_seconds=30, session=db)
        ctx = ToolCallContext(
            tenant_id=str(TEST_TENANT_ID),
            org_id=str(TEST_ORG_ID),
            user_id=str(TEST_USER_ID),
            app_invocation=app,
        )
        return await gateway.execute(ctx, PreparedCall(spec, str(uuid4()), {}))

    assert [(await call()).reason for _ in range(2)] == ["approval_required"] * 2
    async with TestSession() as other:
        assert list(await other.scalars(select(ToolCallWindow))) == []

    policy.default_mode = None
    await db.commit()
    assert [(await call()).reason for _ in range(2)] == [None, "tool_rate_limited"]
    assert len(sent) == 1
