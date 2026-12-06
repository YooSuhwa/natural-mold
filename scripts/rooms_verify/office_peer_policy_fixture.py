"""Seed a native peer approval for Office browser QA in the isolated test database."""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from psycopg import connect
from psycopg.types.json import Json


def main() -> None:
    environment, tenant, agent, action = sys.argv[1:]
    settings = json.loads(Path(environment).read_text())
    url = settings["ROOMS_FIXTURE_ADMIN_URL"]
    database = urlsplit(url).path
    runtime = urlsplit(settings["DATABASE_URL"])
    if not (
        database.startswith("/moldy_e2e_scripted_")
        and database == runtime.path
        and runtime.hostname in {"localhost", "127.0.0.1"}
        and settings.get("E2E_SCRIPTED_MODEL_ENABLED") == "true"
    ):
        raise ValueError("Expected the isolated scripted Room database")
    tenant_id, key = UUID(tenant), f"agent:{UUID(agent)}"
    with connect(url) as db:
        if action == "install":
            db.execute(
                """INSERT INTO resource_policies
                   (id, tenant_id, resource_key, default_mode, allowed_modes)
                   VALUES (%s, %s, %s, 'always', %s)""",
                (uuid4(), tenant_id, key, Json(["always"])),
            )
        elif action == "remove":
            db.execute(
                "DELETE FROM resource_policies WHERE tenant_id = %s AND resource_key = %s",
                (tenant_id, key),
            )
        else:
            raise ValueError("Expected install or remove")


if __name__ == "__main__":
    main()
