"""Read the selected chat path inside a single isolated gateway browser test."""

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import select


def check_target() -> None:
    root = Path(os.environ["MOLDY_TEST_RUN_ROOT"])
    backend = Path(os.environ["MOLDY_BACKEND_SOURCE_ROOT"])
    if not (
        os.environ.get("E2E_LANE") == "scripted"
        and os.environ.get("E2E_PROJECT") == "scripted-full"
        and os.environ.get("MOLDY_DISABLE_ENV_FILE") == "true"
        and root.is_absolute()
        and root.is_dir()
        and root.name.startswith(".moldy-test-run.e2e-")
        and backend.is_absolute()
        and backend.resolve() == Path(__file__).resolve().parents[1]
    ):
        raise ValueError("An owned scripted E2E run is required")
    sys.path[:0] = [str(backend), str(backend.parent / "scripts")]
    from e2e_runner_contract import E2eDsns, parse_e2e_dsns

    parse_e2e_dsns(
        E2eDsns(
            os.environ["DATABASE_URL"],
            os.environ["DATABASE_URL_SYNC"],
            os.environ["INTEGRATION_DATABASE_URL"],
        ),
        "scripted",
    )


async def inspect(tenant: UUID, org: UUID, *ids: UUID) -> None:
    from app.database import SessionTenant, engine, tenant_session
    from app.models.conversation_run import ConversationRun
    from app.seed.e2e_scope import E2E_ORG_ID, E2E_TENANT_ID

    if (tenant, org) != (E2E_TENANT_ID, E2E_ORG_ID):
        raise ValueError("Only the development fixture organization may be inspected")
    if not ids:
        print("[]")
        return
    conversation, *runs = ids
    query = select(
        ConversationRun.id,
        ConversationRun.llm_path,
        ConversationRun.llm_fallback_reason,
        ConversationRun.execution_contract_version,
    ).where(
        ConversationRun.tenant_id == tenant,
        ConversationRun.org_id == org,
        ConversationRun.conversation_id == conversation,
        ConversationRun.id.in_(runs),
    )
    try:
        async with tenant_session(SessionTenant(tenant)) as db:
            rows = {
                key: {"path": path, "fallback": reason, "contract": version}
                for key, path, reason, version in (await db.execute(query)).all()
            }
            print(json.dumps([rows[key] for key in runs]))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    check_target()
    asyncio.run(inspect(*(UUID(arg) for arg in sys.argv[1:])))
