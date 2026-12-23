"""The tenant's receipt lock guards the installation's first settings insert under RLS."""

import asyncio

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import database
from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.conversation_gate.korean_detector import (
    NOT_AVAILABLE,
    current_service,
    pinned_detector_version,
)
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.models.guardrail_model_setting import GuardrailModelSetting
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab


async def test_saved_model_pin_with_full_tenant_pool_and_no_settings_row(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    monkeypatch.setattr(settings, "guardrail_pii_model_api_key", "environment-test-token")
    engine = create_async_engine(async_url(lab.app_url), pool_size=1, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "async_session", sessions)
    monkeypatch.setattr(database, "_guardrail_metadata_engines", {})
    context = database.SessionTenant(lab.tenant_a)
    saved_url = "http://pii-detector:8095"
    saved_token = "saved-platform-test-token"
    try:
        async with database.platform_session(
            "guardrail.model_settings", maker=sessions
        ) as platform:
            credential = await credential_service.create(
                platform,
                CredentialCreation("http_bearer", "Korean model", {"token": saved_token}),
                PlatformScope(),
            )
            await platform.commit()
        saved = sa.insert(GuardrailModelSetting).values(
            id=1, enabled=True, url=saved_url, credential_id=credential.id
        )
        async with database.tenant_session(context, maker=sessions) as tenant:
            assert await pinned_detector_version(tenant, lock=True) == NOT_AVAILABLE
            with lab.admin.begin() as operator:
                operator.execute(sa.text("SET LOCAL lock_timeout='100ms'"))
                with pytest.raises(OperationalError) as blocked:
                    operator.execute(saved)
                assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with lab.admin.begin() as operator:
            operator.execute(saved)
        async with database.tenant_session(context, maker=sessions) as tenant:
            assert await tenant.scalar(sa.select(GuardrailModelSetting.id)) is None
            assert await pinned_detector_version(tenant, lock=True) != NOT_AVAILABLE
            async with asyncio.timeout(15):
                service = await current_service()
            assert service.enabled and service.source == "saved" and service.url == saved_url
            assert service.api_key == saved_token
    finally:
        await database.shutdown_database()
