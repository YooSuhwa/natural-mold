from sqlalchemy import inspect

from app.database import Base
from app.migrations.org_authz_v1.rls_manifest import DIRECT_TENANT
from app.migrations.org_authz_v1.rls_policies import table_policy


def test_moldy_tables_have_private_owner_boundaries():
    names = {
        "profiles",
        "contexts",
        "requests",
        "work",
        "steps",
        "confirmations",
        "outbox",
        "deliveries",
        "context_summaries",
        "decisions",
        "search_items",
    }
    for suffix in sorted(names):
        name = f"moldy_{suffix}"
        assert name in Base.metadata.tables
        assert name in DIRECT_TENANT
        columns = inspect(Base.metadata.tables[name]).columns
        for key in ("tenant_id", "org_id", "user_id"):
            assert not columns[key].nullable
            policy = table_policy(str, name)
            for rule in (policy.read, policy.write):
                assert f"app.{key}" in rule


def test_managed_marker_uses_only_a_database_default_for_legacy_inserts():
    from sqlalchemy import insert
    from sqlalchemy.dialects.postgresql import dialect

    from app.models.agent import Agent

    marker = Agent.__table__.c.is_moldy_managed
    assert not marker.nullable and marker.default is None
    assert str(marker.server_default.arg) == "false"
    statement = insert(Agent).values(name="regular", system_prompt="test")
    assert "is_moldy_managed" not in statement.compile(dialect=dialect()).params
    managed = statement.values(is_moldy_managed=True)
    assert managed.compile(dialect=dialect()).params["is_moldy_managed"] is True
