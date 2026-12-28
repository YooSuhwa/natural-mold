from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory

from alembic import command
from app.config import settings
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.tool import Tool
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

pytestmark = pytest.mark.integration
TARGET = "ts01_tool_search_text"


def test_search_upgrade_keeps_approved_tools_and_existing_links_unpinned(monkeypatch):
    migration = ScriptDirectory.from_config(
        alembic_config(sa.URL.create("postgresql"))
    ).get_revision(TARGET)
    assert migration and isinstance(migration.down_revision, str)
    before = migration.down_revision
    with rls_lab(revision=before) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        tool, server, remote = uuid4(), uuid4(), uuid4()
        with lab.admin.begin() as db:
            tenant, org, owner, agent = _actor(db, lab.tenant_a)
            scope = {"tenant_id": tenant, "org_id": org, "user_id": owner}
            db.execute(
                sa.insert(Tool).values(
                    id=tool, **scope, name="saved", definition_key="http_request"
                )
            )
            db.execute(
                sa.insert(McpServer).values(
                    id=server, **scope, name="reports", transport="streamable_http"
                )
            )
            db.execute(sa.insert(McpTool).values(id=remote, server_id=server, name="search_report"))
            for table, column, target in (
                ("agent_tools", "tool_id", tool),
                ("agent_mcp_tools", "mcp_tool_id", remote),
            ):
                link = sa.Table(table, sa.MetaData(), autoload_with=db)
                db.execute(
                    link.insert().values(
                        agent_id=agent, call_name="saved_" + table, **{column: target}
                    )
                )
        command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            for name in ("tools", "mcp_tools"):
                row = sa.Table(name, sa.MetaData(), autoload_with=db)
                assert isinstance(row.c.search_text.type, sa.String)
                assert row.c.search_text.type.length == 300
                assert db.execute(sa.select(row.c.search_text)).scalar_one() is None
                db.execute(row.update().values(search_text="문서를 찾습니다."))
            for table in ("agent_tools", "agent_mcp_tools"):
                link = sa.Table(table, sa.MetaData(), autoload_with=db)
                assert db.execute(sa.select(link.c.pinned)).scalar_one() is False
                db.execute(link.update().values(pinned=True))
        command.downgrade(config, before)
        with lab.admin.begin() as db:
            for table in ("agent_tools", "agent_mcp_tools"):
                link = sa.Table(table, sa.MetaData(), autoload_with=db)
                assert "pinned" not in link.c
                assert db.execute(sa.select(link.c.call_name)).scalar_one() == "saved_" + table
            for name in ("tools", "mcp_tools"):
                row = sa.Table(name, sa.MetaData(), autoload_with=db)
                assert "search_text" not in row.c
                assert db.execute(sa.select(row.c.id)).scalar_one() in (tool, remote)
