"""The scripted browser owns the synthetic catalog entries. Never touch a normal installation."""

import json
import os
import sys
from urllib.parse import unquote, urlparse
from uuid import UUID, uuid5

import psycopg
from psycopg.types.json import Jsonb


def main() -> None:
    dsn = os.environ["DATABASE_URL_SYNC"]
    target = urlparse(dsn)
    database = unquote(target.path[1:])
    if (
        not os.environ.get("MOLDY_TEST_RUN_ROOT")
        or os.environ.get("E2E_LANE") != "scripted"
        or target.hostname != "127.0.0.1"
        or not (database == "moldy_e2e_scripted" or database.startswith("moldy_e2e_scripted_"))
    ):
        raise ValueError("Tool search fixtures require the isolated scripted database")
    agent = UUID(sys.argv[1])
    port = int(sys.argv[2])
    names = [f"library_catalog_{i:03}" for i in range(1, 400)]
    ids = [uuid5(agent, name) for name in names]
    with psycopg.connect(dsn) as db:
        if sys.argv[3] == "cleanup":
            db.execute(
                "DELETE FROM tools WHERE id=ANY(%s) AND definition_key='http_request' AND "
                "parameters->>'url' LIKE %s",
                (ids, f"http://127.0.0.1:{port}/library/%"),
            )
            return
        row = db.execute(
            "SELECT a.user_id,a.org_id,a.tenant_id FROM agents a JOIN models m ON "
            "m.id=a.model_id WHERE a.id=%s AND m.provider='e2e_scripted'",
            (agent,),
        ).fetchone()
        if row is None:
            raise ValueError("Missing scripted library agent")
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO tools (id,user_id,org_id,tenant_id,definition_key,name,description,"
                "parameters,enabled,created_at,updated_at) VALUES "
                "(%s,%s,%s,%s,'http_request',%s,%s,%s,true,now(),now())",
                [
                    (
                        identifier,
                        *row,
                        name,
                        f"Read entry {i} in a local catalog of periodicals by collection.",
                        Jsonb({"method": "GET", "url": f"http://127.0.0.1:{port}/library/{i}"}),
                    )
                    for i, (identifier, name) in enumerate(zip(ids, names, strict=True), 1)
                ],
            )
    print(json.dumps(list(map(str, ids))))


if __name__ == "__main__":
    main()
