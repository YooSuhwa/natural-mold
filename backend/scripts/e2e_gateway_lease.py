"""Read the selected chat path and approved tool receipts in an isolated gateway test."""

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import raiseload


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
    from app.models import ApprovalGrant as Grant
    from app.models import ConversationRun
    from app.models import ConversationRunToolReceipt as Receipt
    from app.seed.e2e_scope import E2E_ORG_ID, E2E_TENANT_ID
    from app.tool_gateway.approval_receipt import ApprovalReceipt

    if (tenant, org) != (E2E_TENANT_ID, E2E_ORG_ID):
        raise ValueError("Only the development fixture organization may be inspected")
    if not ids:
        print("[]")
        return
    conversation, *runs = ids
    query = (
        select(ConversationRun)
        .options(raiseload("*"))
        .where(
            ConversationRun.tenant_id == tenant,
            ConversationRun.org_id == org,
            ConversationRun.conversation_id == conversation,
            ConversationRun.id.in_(runs),
        )
    )
    writes = (
        select(Receipt, Grant)
        .select_from(Receipt)
        .outerjoin(
            Grant,
            and_(
                Grant.id == Receipt.approval_grant_id,
                Grant.tenant_id == Receipt.tenant_id,
                Grant.org_id == Receipt.org_id,
                Grant.consumed_run_id == Receipt.run_id,
                Grant.tool_call_id == Receipt.tool_call_id,
                Grant.call_name == Receipt.tool_name,
                Grant.resource_key == Receipt.resource_key,
            ),
        )
        .where(
            Receipt.tenant_id == tenant,
            Receipt.org_id == org,
            Receipt.run_id.in_(query.with_only_columns(ConversationRun.id)),
        )
    )
    try:
        async with tenant_session(SessionTenant(tenant)) as db:
            selected = {run.id: run for run in await db.scalars(query)}
            receipts: dict[UUID, list[dict[str, str | None]]] = {key: [] for key in runs}
            for row, grant in await db.execute(writes):
                run = selected[row.run_id]
                if (
                    grant is None
                    or grant.subject_user_id != run.user_id
                    or grant.invalid_reason is not None
                ):
                    raise ValueError("Expected a grant for the approved application")
                if row.outcome == "unknown" and row.result_json is not None:
                    raise ValueError("An unconfirmed write cannot have a saved result")
                if run.execution_contract_version is None:
                    if grant.args_digest != row.arguments_sha256:
                        raise ValueError("Direct receipt does not match the approved arguments")
                    binding = "direct"
                else:
                    approval = ApprovalReceipt(
                        grant_id=grant.id,
                        call_id=grant.tool_call_id,
                        tool_name=grant.call_name,
                        resource_key=grant.resource_key,
                        grant_digest=grant.args_digest,
                        receipt_digest=row.arguments_sha256,
                    )
                    if grant.args_digest == row.arguments_sha256 or not approval.matches(run):
                        raise ValueError("Recovery receipt is not bound to the approved arguments")
                    binding = "recovery"
                receipts[row.run_id].append(
                    {
                        "call": row.tool_call_id,
                        "resource": row.resource_key,
                        "effect": row.effect_kind,
                        "status": row.status,
                        "outcome": row.outcome,
                        "approval": str(grant.approval_request_id),
                        "asked": str(grant.run_id),
                        "grant": grant.status,
                        "binding": binding,
                    }
                )
            rows = {
                run.id: {
                    "path": run.llm_path,
                    "fallback": run.llm_fallback_reason,
                    "contract": run.execution_contract_version,
                    "receipts": receipts[run.id],
                }
                for run in selected.values()
            }
            print(json.dumps([rows[key] for key in runs]))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    check_target()
    asyncio.run(inspect(*(UUID(arg) for arg in sys.argv[1:])))
