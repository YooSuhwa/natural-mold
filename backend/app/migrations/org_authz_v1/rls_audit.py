import hashlib
import json
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.migrations.org_authz_v1.rls_manifest import (
    CLASSIFIED,
    RUNTIME_EXEMPT,
    SEPARATE_READ_TABLES,
    classified_tables,
)
from app.security.rls_role_check import TABLES_WITHOUT_UPDATE

_POLICIES = sa.text("""
    SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
           p.polname, p.polcmd::text AS polcmd, p.polpermissive, p.polroles::text,
           pg_get_expr(p.polqual,c.oid), pg_get_expr(p.polwithcheck,c.oid),
           has_table_privilege(:role,c.oid,'SELECT') AND
           has_table_privilege(:role,c.oid,'INSERT') AND
           CASE WHEN c.relname = 'audit_events' THEN
              NOT has_table_privilege(:role,c.oid,'DELETE,TRUNCATE') AND
              NOT has_any_column_privilege(:role,c.oid,'UPDATE') AND
              has_function_privilege(:role,
                  to_regprocedure('public.purge_deleted_tenant_audit(uuid)'), 'EXECUTE') AND
              has_function_privilege(:role,
                  to_regprocedure('public.purge_audit_events(uuid,timestamp,integer)'), 'EXECUTE')
           ELSE has_table_privilege(:role,c.oid,'DELETE') END AS writable,
           has_table_privilege(:role,c.oid,'UPDATE') AS updatable
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    LEFT JOIN pg_policy p ON p.polrelid=c.oid
    WHERE n.nspname=current_schema() AND c.relkind IN ('r','p')
    ORDER BY c.relname,p.polname
""")
_SEQUENCES = sa.text("""
    SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname=current_schema() AND c.relkind='S' AND NOT
          (has_sequence_privilege(:role,c.oid,'USAGE')
           AND has_sequence_privilege(:role,c.oid,'SELECT') =
               (c.relname <> 'room_assignment_status_outbox_seq_seq')
           AND NOT has_sequence_privilege(:role,c.oid,'UPDATE'))
""")
_DEFAULTS = sa.text("""
    SELECT a.defaclobjtype::text, d.privilege_type
    FROM pg_default_acl a CROSS JOIN LATERAL aclexplode(a.defaclacl) d
    WHERE a.defaclrole=current_user::regrole
      AND a.defaclnamespace IN (0, current_schema()::regnamespace)
      AND d.grantee=CAST(:role AS regrole)
""")


def audit(connection: Connection, role: str) -> dict[str, str]:
    classified_tables(connection)
    problems = []
    signatures: dict[str, str] = {}
    seen_reads: set[str] = set()
    for row in connection.execute(_POLICIES, {"role": role}):
        name = row.relname
        read = name in SEPARATE_READ_TABLES and row.polname == "tenant_boundary_read"
        if read:
            seen_reads.add(name)
        if (name in signatures) != read:
            problems.append(f"{name} unexpected policy set")
        if name not in RUNTIME_EXEMPT and not (
            row.relrowsecurity
            and row.relforcerowsecurity
            and row.polname == ("tenant_boundary_read" if read else "tenant_boundary")
            and row.polcmd == ("r" if read else "*")
            and row.polpermissive
            and row[6] == "{0}"
            and row[7]
            and (row[8] is None if read else row[8])
        ):
            problems.append(f"{name} policy")
        if name != "alembic_version" and (
            not row.writable or (row.updatable != (name not in TABLES_WITHOUT_UPDATE))
        ):
            problems.append(f"{name} DML")
        previous = signatures.get(name, "")
        signatures[name] = hashlib.sha256(
            (previous + json.dumps(tuple(row[1:9]))).encode()
        ).hexdigest()
    problems.extend(
        f"{name} missing separate read" for name in sorted(SEPARATE_READ_TABLES - seen_reads)
    )
    problems.extend(f"{name} missing table" for name in sorted(CLASSIFIED - signatures.keys()))
    problems.extend(f"{name} sequence" for name in connection.scalars(_SEQUENCES, {"role": role}))
    defaults = set(connection.execute(_DEFAULTS, {"role": role}).tuples())
    for kind, rights in [
        ("r", ("SELECT", "INSERT", "UPDATE", "DELETE")),
        ("S", ("SELECT", "USAGE")),
    ]:
        for right in rights:
            if (kind, right) not in defaults:
                problems.append(f"default {kind} {right}")
    if problems:
        raise ValueError(", ".join(problems))
    return signatures


def check_reference(signatures: dict[str, str], reference: Path, *, write: bool) -> None:
    if write:
        with reference.open("x", encoding="utf-8") as output:
            json.dump(signatures, output, sort_keys=True, indent=2)
        return
    baseline = json.loads(reference.read_text(encoding="utf-8"))
    if not isinstance(baseline, dict) or not baseline:
        raise ValueError("Invalid RLS reference")
    differences = sorted(
        name
        for name in signatures.keys() | baseline.keys()
        if name not in signatures or signatures[name] != baseline.get(name)
    )
    if differences:
        raise ValueError("RLS reference differs: " + ", ".join(differences))
