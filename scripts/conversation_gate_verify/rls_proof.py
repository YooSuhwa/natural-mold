"""Verify the disposable app login and read a protected turn in two company scopes."""

import argparse
import asyncio
import json
import re
from dataclasses import asdict
from pathlib import Path

from app.security.rls_role_check import read_role_facts, rls_role_issues
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_ROLE = text("""
    SELECT current_user, has_schema_privilege(current_user, 'public', 'CREATE'),
           count(*) FILTER (WHERE pg_has_role(c.relowner, 'MEMBER')),
           count(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity)
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
""")
_SINGLE_TURN = text("""
    SELECT c.id, c.tenant_id, c.user_id
    FROM conversations c JOIN ag_ui_command_receipts a ON a.conversation_id = c.id
    WHERE a.request_digest_version LIKE 'tenant-hmac-v1:%'
      AND 1 = (SELECT count(*) FROM conversation_run_inputs i WHERE i.conversation_id = c.id)
      AND 1 = (SELECT count(*) FROM conversation_runs r WHERE r.conversation_id = c.id)
      AND EXISTS (SELECT 1 FROM conversation_runs r
                  WHERE r.conversation_id = c.id AND r.status = 'completed')
    ORDER BY a.created_at DESC LIMIT 1
""")
_CLIENTS = text("""
    SELECT usename, count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND pid <> pg_backend_pid() AND usename IS NOT NULL
    GROUP BY usename
""")
_SCOPE = text("""
    SELECT set_config('app.scope', '', true),
           set_config('app.tenant_id', :tenant, true),
           set_config('app.user_id', :user, true)
""")
_COUNTS = text("""
    SELECT (SELECT count(*) FROM conversations WHERE id = :id) AS conversations,
           (SELECT count(*) FROM conversation_run_inputs WHERE conversation_id = :id) AS inputs,
           (SELECT count(*) FROM conversation_runs WHERE conversation_id = :id) AS runs,
           (SELECT count(*) FROM ag_ui_command_receipts WHERE conversation_id = :id) AS receipts
""")


async def role_evidence(db: AsyncSession) -> dict[str, object]:
    facts = await read_role_facts(db)
    issues = rls_role_issues(facts)
    if issues:
        raise RuntimeError(" ".join(issues))
    role, creates, owned, forced = (await db.execute(_ROLE)).one()
    if role != "gate_verify_app" or creates or owned or not forced:
        raise RuntimeError("Unexpected app role, table ownership or RLS configuration")
    return {
        "role": role,
        "publicTablesOwned": owned,
        "canCreateInPublic": creates,
        "forcedRlsTables": forced,
        **asdict(facts),
    }


async def turn_evidence(sessions: async_sessionmaker[AsyncSession]) -> dict[str, object]:
    # Discover fixture IDs in platform scope, then start separate tenant-only read transactions.
    async with sessions.begin() as lookup:
        await lookup.execute(text("SET TRANSACTION READ ONLY"))
        await lookup.execute(text("SET LOCAL app.scope = 'platform'"))
        fixture = (await lookup.execute(_SINGLE_TURN)).one_or_none()
        if fixture is None:
            raise RuntimeError("First complete a protected single-turn journey on this DB")
        conversation, owner, user = fixture
        other = await lookup.scalar(
            text("SELECT id FROM tenants WHERE id <> :owner ORDER BY id LIMIT 1"), {"owner": owner}
        )
        if other is None:
            raise RuntimeError("Provision a second company before checking tenant visibility")
        clients = dict((await lookup.execute(_CLIENTS)).tuples().all())
        if set(clients) != {"gate_verify_app"}:
            raise RuntimeError("Unexpected database client principals during verification")

    scoped = {}
    for label, tenant, expected in (("owner", owner, 1), ("other", other, 0)):
        async with sessions.begin() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            await db.execute(_SCOPE, {"tenant": str(tenant), "user": str(user)})
            row = (await db.execute(_COUNTS, {"id": conversation})).mappings().one()
            scoped[label] = dict(row)
            if any(count != expected for count in row.values()):
                raise RuntimeError(f"Unexpected protected turn visibility for the {label} tenant")
    return {"runtimeClients": clients, "scopedReadCounts": scoped}


async def verify(run: Path, *, turn: bool) -> None:
    # Only a live private cluster has the app password file. Down removes it with PGDATA.
    passfile = run / "pg/.gate-app.pgpass"
    if (run / "CLEANED").exists() or not passfile.is_file():
        raise RuntimeError("A live verify-moldy --rls stack is required")
    port = re.search(r"^PG_PORT=(\d+)$", (run / "state.env").read_text(), re.MULTILINE)
    if port is None:
        raise RuntimeError("The verify-moldy run has no PostgreSQL port")
    url = URL.create(
        "postgresql+psycopg",
        username="gate_verify_app",
        host="127.0.0.1",
        port=int(port[1]),
        database="moldy",
        query={"passfile": str(passfile.resolve())},
    )
    engine = create_async_engine(url)
    try:
        sessions = async_sessionmaker(engine)
        async with sessions.begin() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            proof = await role_evidence(db)
        if turn:
            proof.update(await turn_evidence(sessions))
        destination = run / "evidence" / ("rls-visibility.json" if turn else "role.json")
        destination.write_text(json.dumps(proof, indent=2) + "\n")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--turn", action="store_true", help="Verify an existing protected turn")
    args = parser.parse_args()
    asyncio.run(verify(args.run, turn=args.turn))
