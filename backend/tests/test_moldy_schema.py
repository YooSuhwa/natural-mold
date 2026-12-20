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
