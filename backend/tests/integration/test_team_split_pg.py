import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from tests.authz import prepared_adapter_testkit as adapter
from tests.integration.test_execution_contract import engines as engines
from tests.integration.test_execution_contract import isolated_urls as isolated_urls
from tests.test_team_split import handoff, mixed_peers

pytestmark = pytest.mark.integration


def configure(engines, monkeypatch):
    admin, app = engines
    sessions = async_sessionmaker(app, expire_on_commit=False)
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    seed = adapter.seed_graph

    async def seed_enrolled(*args, **kwargs):
        graph = await seed(*args, **kwargs)
        ctx = graph.context
        monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
        return graph

    monkeypatch.setattr(adapter, "seed_graph", seed_enrolled)
    for name in (
        "app.chat_recovery.fence",
        "app.services.agent_execution_runtime",
        "app.async_tasks.slots",
    ):
        monkeypatch.setattr(name + ".async_session", sessions)
    return admin, sessions


async def test_mixed_roles_with_rls(engines, monkeypatch, tmp_path):
    admin, _ = configure(engines, monkeypatch)
    async with AsyncSession(admin, expire_on_commit=False) as db:
        await mixed_peers(db, tmp_path, monkeypatch)


@pytest.mark.parametrize("dynamic", [False, True])
async def test_collect_from_fresh_checkpoint_reader(engines, monkeypatch, tmp_path, dynamic):
    from uuid import uuid4

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection, sql
    from psycopg.conninfo import make_conninfo

    from tests.authz import prepared_materialization_testkit as kit

    admin, sessions = configure(engines, monkeypatch)
    base = admin.url.set(drivername="postgresql").render_as_string(hide_password=False)
    schema = f"team_split_{uuid4().hex}"
    name = sql.Identifier(schema)
    dsn = make_conninfo(base, options=f"-c search_path={schema}")
    async with await AsyncConnection.connect(base, autocommit=True) as control:
        await control.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            async with (
                AsyncPostgresSaver.from_conn_string(dsn) as writer,
                AsyncPostgresSaver.from_conn_string(dsn) as reader,
                AsyncSession(admin, expire_on_commit=False) as db,
            ):
                await writer.setup()
                monkeypatch.setattr(kit, "InMemorySaver", lambda: writer)
                await handoff(
                    db, tmp_path, monkeypatch, dynamic, "finished", reader=reader, sessions=sessions
                )
        finally:
            await control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
