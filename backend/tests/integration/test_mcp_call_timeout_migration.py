"""On PostgreSQL the call limit of an MCP server arrives empty, keeps its range and goes again."""

from uuid import uuid4

import pytest
import sqlalchemy as sa

from alembic import command
from app.config import settings
from app.models.mcp_server import MAX_CALL_TIMEOUT_SECONDS
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject

pytestmark = pytest.mark.integration

BEFORE = "c7119_agent_avatar_source"
TARGET = "c448_mcp_call_timeout"
_NAMES = sa.text("SELECT name FROM mcp_servers")


def test_existing_servers_arrive_without_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            graph = insert_work_graph(db, lab.tenant_a)
            before = sa.Table("mcp_servers", sa.MetaData(), autoload_with=db)
            assert "call_timeout_seconds" not in before.c
            db.execute(
                before.insert().values(
                    id=uuid4(),
                    user_id=graph["users"],
                    org_id=graph["organizations"],
                    tenant_id=graph["tenants"],
                    name="Reports",
                    transport="streamable_http",
                    url="https://mcp.example.test/mcp",
                    status="connected",
                )
            )

        command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            servers = sa.Table("mcp_servers", sa.MetaData(), autoload_with=db)
            assert db.scalar(sa.select(servers.c.call_timeout_seconds)) is None
            for allowed in (1, MAX_CALL_TIMEOUT_SECONDS, None):
                db.execute(servers.update().values(call_timeout_seconds=allowed))
            for refused in (0, MAX_CALL_TIMEOUT_SECONDS + 1):
                _reject(
                    db,
                    servers.update().values(call_timeout_seconds=refused),
                    "23514",
                    constraint="ck_mcp_servers_call_timeout_seconds",
                )

        command.downgrade(config, BEFORE)
        with lab.admin.begin() as db:
            columns = {column["name"] for column in sa.inspect(db).get_columns("mcp_servers")}
            assert "call_timeout_seconds" not in columns
            assert db.scalars(_NAMES).all() == ["Reports"]
