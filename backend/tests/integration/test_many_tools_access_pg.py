"""The rows a run was given its permission for stay as they are until the boundary ends."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.authz.execution_pins import ResourcePin, bindings_current, definition_pins
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import function_definitions_current, mcp_definitions_current
from app.config import settings
from app.database import tenant_session
from app.models.mcp_tool import McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from tests.execution_contract.test_access_many_tools import attach_functions, attach_remote
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.integration.test_execution_contract import seed_chat

pytestmark = pytest.mark.integration


async def test_runs_with_the_same_tools_hold_them_in_turn(
    engines: tuple[AsyncEngine, AsyncEngine], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, app = engines
    ctx = OrgContext(uuid4(), uuid4(), uuid4())
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    sessions = async_sessionmaker(app, expire_on_commit=False)
    async with AsyncSession(owner, expire_on_commit=False) as db:
        _, agent = await seed_chat(db, ctx)
        mine = await attach_functions(db, ctx, agent, 20)
        remote = await attach_remote(db, ctx, agent, 20)
        await db.commit()
    pins = [row.pin for row in (*mine, *remote)]

    async def allowed(db: AsyncSession, asked: list[ResourcePin]) -> bool:
        definitions = definition_pins(tuple(asked))
        functions = [pin for pin in definitions if pin.kind == "tool"]
        others = [pin for pin in definitions if pin.kind == "mcp"]
        return (
            await mcp_definitions_current(db, ctx, agent, others)
            and await function_definitions_current(db, ctx, agent, functions)
            and await bindings_current(db, ctx, ctx.user_id, asked)
        )

    async with tenant_session(ctx, maker=sessions) as running:
        assert await allowed(running, pins)
        async with tenant_session(ctx, maker=sessions) as editing:
            for model, keys in (
                (Tool, [row.tool.id for row in mine]),
                (McpTool, [row.tool.id for row in remote]),
                (ResourceCredentialBinding, [row.binding.id for row in mine if row.binding]),
            ):
                rows = select(model.id).where(model.id.in_(keys))
                assert len((await editing.scalars(rows)).all()) == 20
                assert not (await editing.scalars(rows.with_for_update(skip_locked=True))).all()

    async def boundary(asked: list[ResourcePin]) -> bool:
        async with tenant_session(ctx, maker=sessions) as db:
            answer = await allowed(db, asked)
            await db.commit()
            return answer

    assert all(await asyncio.gather(*(boundary(order) for order in [pins, pins[::-1]] * 4)))
