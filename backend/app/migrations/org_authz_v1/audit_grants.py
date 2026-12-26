from sqlalchemy import Connection, text

DAILY_PURGE = "public.purge_audit_events(uuid, timestamp, integer)"
TENANT_PURGE = "public.purge_deleted_tenant_audit(uuid)"
AUDIT_PURGES = f"{DAILY_PURGE}, {TENANT_PURGE}"


def grant_audit_access(db: Connection, role: str) -> None:
    grantee = db.dialect.identifier_preparer.quote_identifier(role)
    db.exec_driver_sql(f"REVOKE ALL ON TABLE public.audit_events FROM {grantee}")
    db.exec_driver_sql(f"GRANT SELECT, INSERT ON TABLE public.audit_events TO {grantee}")
    db.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {AUDIT_PURGES} TO {grantee}")
    if db.scalar(
        text("""
            SELECT has_table_privilege(:role, 'public.audit_events', 'DELETE, TRUNCATE')
                OR has_any_column_privilege(:role, 'public.audit_events', 'UPDATE')
        """),
        {"role": role},
    ):
        raise RuntimeError("Revoke inherited UPDATE, DELETE and TRUNCATE on audit_events.")
