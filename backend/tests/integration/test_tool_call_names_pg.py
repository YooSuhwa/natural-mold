from __future__ import annotations

from hashlib import sha256
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from alembic import command
from app.config import settings
from app.migrations.tool_call_names import backfill
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor

pytestmark = pytest.mark.integration

TARGET = "gw01_tool_call_names"


def _seed(db: Connection, tenant: UUID) -> tuple[UUID, UUID]:
    _, org, user, agent = _actor(db, tenant)
    scope = {"user": user, "tenant": tenant, "org": org, "agent": agent}
    local, server, remote = uuid4(), uuid4(), uuid4()
    db.execute(
        sa.text("""
            INSERT INTO tools
                (id,user_id,tenant_id,org_id,name,definition_key,enabled,created_at,updated_at)
            VALUES (:id,:user,:tenant,:org,'get.weather','http_request',true,now(),now())
        """),
        {**scope, "id": local},
    )
    db.execute(
        sa.text("""
            INSERT INTO mcp_servers
                (id,user_id,tenant_id,org_id,name,transport,url,status,created_at,updated_at)
            VALUES (:id,:user,:tenant,:org,'서버','sse','https://example.test/mcp',
                    'unknown',now(),now())
        """),
        {**scope, "id": server},
    )
    db.execute(
        sa.text("""
            INSERT INTO mcp_tools (id,server_id,name,enabled,created_at,updated_at)
            VALUES (:id,:server,'list_places',true,now(),now())
        """),
        {"id": remote, "server": server},
    )
    db.execute(
        sa.text(
            "INSERT INTO agent_tools (agent_id, tool_id, delegated_by) VALUES (:agent,:tool,:user)"
        ),
        {**scope, "tool": local},
    )
    db.execute(
        sa.text(
            "INSERT INTO agent_mcp_tools (agent_id, mcp_tool_id, delegated_by) "
            "VALUES (:agent,:tool,:user)"
        ),
        {**scope, "tool": remote},
    )
    return local, remote


def test_existing_agents_keep_their_callable_names_and_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = ScriptDirectory.from_config(
        alembic_config(sa.engine.URL.create("postgresql"))
    ).get_revision(TARGET)
    assert revision is not None and isinstance(revision.down_revision, str)
    before = revision.down_revision
    with rls_lab(revision=before) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            examples = [_seed(db, tenant) for tenant in (lab.tenant_a, lab.tenant_b)]
        for iteration in range(2):
            command.upgrade(config, TARGET)
            with lab.admin.begin() as db:
                for local, remote in examples:
                    mark = sha256(f"tool:{local}".encode()).hexdigest()[:8]
                    row = db.execute(
                        sa.text(
                            "SELECT call_name, call_aliases FROM agent_tools WHERE tool_id=:id"
                        ),
                        {"id": local},
                    ).one()
                    assert tuple(row) == (f"get_weather_{mark}", ["get.weather"])
                    row = db.execute(
                        sa.text(
                            "SELECT call_name, call_aliases FROM agent_mcp_tools "
                            "WHERE mcp_tool_id=:id"
                        ),
                        {"id": remote},
                    ).one()
                    assert tuple(row) == ("list_places", [])
                assert backfill(db, apply=True, batch_size=1) == 0
            if iteration == 0:
                command.downgrade(config, before)
                with lab.admin.connect() as db:
                    assert {
                        row[0] for row in db.execute(sa.text("SELECT tool_id FROM agent_tools"))
                    } == {local for local, _ in examples}
                    assert {
                        row[0]
                        for row in db.execute(sa.text("SELECT mcp_tool_id FROM agent_mcp_tools"))
                    } == {remote for _, remote in examples}
