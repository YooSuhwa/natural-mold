from uuid import uuid4

import anyio
import pytest
from sqlalchemy import select

from app.marketplace.mcp_server import publish_mcp_server
from app.marketplace.schemas import PublishMcpServerIn
from app.models.marketplace import MarketplaceItem, MarketplaceVersion
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.integration.test_conversation_run_delete_races import _backend_pid, _wait_for_lock
from tests.integration.test_conversation_run_delete_races import pg_factory as pg_factory
from tests.test_marketplace_listing import _user
from tests.test_marketplace_mcp_server import _server


@pytest.mark.parametrize("repeat", [False, True])
async def test_concurrent_listings(pg_factory, repeat):
    owner = _user(uuid4())
    async with pg_factory() as db:
        context = await ensure_unit_scope(db, owner)
        sources = [
            _server(
                user_id=owner.id,
                name=f"Example {i}",
                headers={},
                credential_id=None,
                url=f"https://sample{i}.example.test/mcp",
            )
            for i in range(2)
        ]
        db.add_all(sources)
        await db.commit()

    async def publish(session, index):
        return await publish_mcp_server(
            session,
            server_id=sources[index].id,
            user=owner,
            context=context,
            body=PublishMcpServerIn(name=("Example", "Example!")[index], visibility="public"),
        )

    async with pg_factory() as first, pg_factory() as second:
        one = await publish(first, 0)
        pid = await _backend_pid(second)

        async def another():
            two = await publish(second, 0 if repeat else 1)
            await second.commit()
            assert (two.id == one.id) is repeat

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(another)
            await _wait_for_lock(first, pid)
            await first.commit()

    async with pg_factory() as check:
        rows = (
            await check.execute(
                select(MarketplaceItem.slug, MarketplaceVersion.id)
                .join(MarketplaceVersion, MarketplaceVersion.item_id == MarketplaceItem.id)
                .where(MarketplaceItem.owner_user_id == owner.id)
            )
        ).all()
        assert len(rows) == (1 if repeat else 2)
        assert len({row.slug for row in rows}) == len(rows)
