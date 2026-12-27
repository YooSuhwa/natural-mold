"""Prepare the company-only scripted model unavailable in the public provider catalog."""

import asyncio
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


async def configure(action: str, tenant_id: UUID, credential_id: UUID) -> None:
    from app.credentials.tenant_encryption import seal
    from app.database import SessionTenant, engine, tenant_session
    from app.models.credential import Credential
    from app.models.organization import Tenant
    from app.models.system_llm_setting import SystemLlmSetting
    from app.seed.e2e_scripted_model import E2E_SCRIPTED_PROVIDER

    name = f"회사 전용 가상 모델 {credential_id.hex[:8]}"
    try:
        async with tenant_session(SessionTenant(tenant_id)) as db, db.begin():
            tenant = await db.get_one(Tenant, tenant_id, with_for_update=True)
            current = await db.scalar(
                select(SystemLlmSetting).where(
                    SystemLlmSetting.role == "text_primary",
                    SystemLlmSetting.tenant_id == tenant_id,
                )
            )
            if current and current.credential_id != credential_id:
                raise ValueError("Unexpected company model in the isolated tenant")
            saved = tenant.limits.get("allow_system_models")
            if action == "block":
                if saved is False or current:
                    raise ValueError("Expected a company inheriting the scripted platform model")
                tenant.limits = {**tenant.limits, "allow_system_models": False}
                print("enabled" if saved is True else "unset")
            elif action == "configure" and not current and saved is False:
                credential = Credential(
                    id=credential_id,
                    tenant_id=tenant_id,
                    scope="tenant",
                    name=name,
                    definition_key=E2E_SCRIPTED_PROVIDER,
                    is_system=True,
                    is_shared=False,
                    status="active",
                )
                await seal(credential, {"api_key": "e2e-scripted"}, db=db)
                db.add(credential)
                await db.flush()
                db.add(
                    SystemLlmSetting(
                        tenant_id=tenant_id,
                        role="text_primary",
                        credential_id=credential_id,
                        model_name="gateway-company-scripted",
                    )
                )
            elif action in {"unset", "enabled"}:
                if current:
                    await db.delete(current)
                    await db.flush()
                credential = await db.get(Credential, credential_id)
                if credential:
                    if (
                        credential.tenant_id != tenant_id
                        or credential.name != name
                        or credential.definition_key != E2E_SCRIPTED_PROVIDER
                    ):
                        raise ValueError("Unexpected company credential")
                    await db.delete(credential)
                limits = dict(tenant.limits)
                if action == "enabled":
                    limits["allow_system_models"] = True
                else:
                    limits.pop("allow_system_models", None)
                tenant.limits = limits
            else:
                raise ValueError("Invalid scripted company setup")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    check_target()
    asyncio.run(configure(sys.argv[1], UUID(sys.argv[2]), UUID(sys.argv[3])))
