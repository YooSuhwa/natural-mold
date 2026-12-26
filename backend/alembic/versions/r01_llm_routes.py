from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "r01_llm_routes"
down_revision = "l03_origin_run"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE llm_routes (
  id uuid CONSTRAINT pk_llm_routes PRIMARY KEY,
  tenant_id uuid NOT NULL CONSTRAINT fk_llm_routes_tenant REFERENCES tenants(id) ON DELETE CASCADE,
  model_id uuid NOT NULL CONSTRAINT fk_llm_routes_model REFERENCES models(id) ON DELETE CASCADE,
  credential_id uuid NOT NULL CONSTRAINT fk_llm_routes_credential
    REFERENCES credentials(id) ON DELETE RESTRICT,
  provider varchar(50) NOT NULL, model_name varchar(200) NOT NULL, base_url varchar(500),
  priority integer NOT NULL DEFAULT 0, enabled boolean NOT NULL DEFAULT true,
    row_version integer NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())
""")
    op.execute("""
CREATE UNIQUE INDEX uq_llm_routes_target ON llm_routes
    (tenant_id, model_id, credential_id, base_url) NULLS NOT DISTINCT
""")
    op.execute("""
CREATE TABLE llm_route_health (
  scope_kind varchar(10) NOT NULL CONSTRAINT ck_llm_route_health_kind
    CHECK (scope_kind IN ('endpoint','key')),
  scope_key varchar(64) NOT NULL,
  state varchar(10) NOT NULL DEFAULT 'closed' CONSTRAINT ck_llm_route_health_state
    CHECK (state IN ('closed','open','half_open')),
  failures integer NOT NULL DEFAULT 0, window_started_at timestamptz NOT NULL DEFAULT now(),
  failure_times json NOT NULL DEFAULT '[]',
  open_until timestamptz, open_seconds integer NOT NULL DEFAULT 60, last_error_kind varchar(40),
  updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_llm_route_health PRIMARY KEY (scope_kind, scope_key))
""")

    db = op.get_bind()
    quote = db.dialect.identifier_preparer.quote_identifier
    role = app_role(db)
    for table in ("llm_routes", "llm_route_health"):
        for statement in create_policy_sql(quote, table_policy(quote, table)):
            db.exec_driver_sql(statement)
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, (table,)):
                db.exec_driver_sql(statement)
        if role:
            db.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(table)} TO {quote(role)}"
            )


def downgrade() -> None:
    op.drop_table("llm_route_health")
    op.drop_table("llm_routes")
