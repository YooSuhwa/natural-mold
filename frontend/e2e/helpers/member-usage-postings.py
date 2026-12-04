"""Seed historical usage for one newly registered member of the isolated scripted E2E DB."""

import os
import sys
from datetime import date, datetime, time
from decimal import Decimal
from urllib.parse import unquote, urlparse
from uuid import UUID, uuid4

import psycopg


def main() -> None:
    url = os.environ["DATABASE_URL_SYNC"]
    database = unquote(urlparse(url).path[1:])
    if database != "moldy_e2e_scripted" and not database.startswith("moldy_e2e_scripted_"):
        raise ValueError("Historical usage requires the isolated scripted database")
    member, org, agent = map(UUID, sys.argv[1:4])
    day = date.fromisoformat(sys.argv[4])
    count, cost = int(sys.argv[5]), Decimal(sys.argv[6])
    with psycopg.connect(url) as conn:
        row = conn.execute(
            "SELECT o.tenant_id, m.model_name FROM organization_members om "
            "JOIN organizations o ON o.id=om.org_id "
            "JOIN agents a ON a.org_id=o.id JOIN models m ON m.id=a.model_id "
            "WHERE om.user_id=%s AND om.org_id=%s AND a.id=%s",
            (member, org, agent),
        ).fetchone()
        if row is None:
            raise ValueError("Member and fixture agent must belong to the specified organization")
        tenant, model = row
        conn.execute(
            "INSERT INTO daily_spend_user "
            "(id,date,user_id,tenant_id,org_id,total_tokens_in,total_tokens_out,"
            "total_cost_usd,request_count,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,now())",
            (uuid4(), day, member, tenant, org, count * 24000, count * 1000, cost, count),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO token_usages (id,agent_id,caller_user_id,tenant_id,org_id,"
                "model_name,prompt_tokens,completion_tokens,total_tokens,estimated_cost,created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,24000,1000,25000,%s,%s)",
                [
                    (
                        uuid4(),
                        agent,
                        member,
                        tenant,
                        org,
                        model,
                        cost / count,
                        datetime.combine(day, time(12)),
                    )
                    for _ in range(count)
                ],
            )


if __name__ == "__main__":
    main()
