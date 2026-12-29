"""Allow audit retention and scheduled tenant disposal through two database functions."""

from alembic import op
from app.migrations.org_authz_v1.audit_grants import (
    AUDIT_PURGES,
    grant_audit_access,
)
from app.migrations.org_authz_v1.rls_activation import app_role

revision = "au01_audit_append_only"
down_revision = "o01_gateway_activity_indexes"
branch_labels = None
depends_on = None

_DAILY = """
CREATE FUNCTION public.purge_audit_events(p_tenant uuid, p_copied_before timestamp, p_limit integer)
RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  WITH period AS (
    SELECT id, CASE WHEN json_typeof(settings->'audit_retention_days') = 'number'
        AND settings->>'audit_retention_days' ~ '^[0-9]{2,4}$'
      THEN CASE WHEN (settings->>'audit_retention_days')::integer BETWEEN 90 AND 3650
        THEN (settings->>'audit_retention_days')::integer ELSE 365 END
      ELSE 365 END AS days
    FROM public.tenants WHERE id = p_tenant
      AND (current_setting('app.scope', true) = 'platform'
           OR current_setting('app.tenant_id', true) = p_tenant::text
           OR NOT (SELECT relrowsecurity FROM pg_catalog.pg_class
                   WHERE oid = 'public.audit_events'::regclass))),
  gone AS (DELETE FROM public.audit_events WHERE id IN (
    SELECT a.id FROM public.audit_events a JOIN period p ON a.tenant_id = p.id
     WHERE a.created_at < p_copied_before
       AND a.created_at < (now() AT TIME ZONE 'UTC') - make_interval(days => p.days)
     ORDER BY a.created_at, a.id LIMIT COALESCE(p_limit, 1000)) RETURNING 1)
  SELECT count(*)::integer FROM gone
$$
"""

_TENANT = """
CREATE FUNCTION public.purge_deleted_tenant_audit(p_tenant uuid)
RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  WITH gone AS (DELETE FROM public.audit_events
    WHERE (tenant_id = p_tenant OR
           (tenant_id IS NULL AND target_type = 'tenant' AND target_id = p_tenant::text))
      AND EXISTS (SELECT 1 FROM public.tenants
                  WHERE id = p_tenant AND status = 'deletion_scheduled'
                    AND deletion_due_at <= now())
      AND (current_setting('app.scope', true) = 'platform'
           OR NOT (SELECT relrowsecurity FROM pg_catalog.pg_class
                   WHERE oid = 'public.audit_events'::regclass))
    RETURNING 1)
  SELECT count(*)::integer FROM gone
$$
"""


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return
    db.exec_driver_sql("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_events FROM PUBLIC")
    db.exec_driver_sql(_DAILY)
    db.exec_driver_sql(_TENANT)
    db.exec_driver_sql(f"REVOKE ALL ON FUNCTION {AUDIT_PURGES} FROM PUBLIC")
    if role := app_role(db):
        grant_audit_access(db, role)


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return
    db.exec_driver_sql(f"DROP FUNCTION {AUDIT_PURGES}")
    if role := app_role(db):
        grantee = db.dialect.identifier_preparer.quote_identifier(role)
        db.exec_driver_sql(f"GRANT UPDATE, DELETE ON TABLE public.audit_events TO {grantee}")
