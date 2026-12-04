"""Confirm a room membership after a real OpenFGA write outage using the PostgreSQL app role."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from openfga_sdk.client import OpenFgaClient
from openfga_sdk.models.create_store_request import CreateStoreRequest
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.authz import jobs
from app.authz.client import open_client, sdk_configuration
from app.authz.config import AuthzSettings
from app.authz.model_document import sdk_model
from app.authz.principal import Principal
from app.authz.revocation_overlay import DbRevocationOverlay
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.config import settings
from app.database import platform_sessions, tenant_session
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.authz import AuthzOutbox
from app.models.organization import Tenant
from app.models.room import RoomMemberPeriod
from app.services import rooms
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.openfga_fixture import openfga_url as openfga_url
from tests.authz.test_ag_ui_command_receipt_integration import actor


@pytest.fixture
async def live_config(openfga_url: str) -> AsyncIterator[AuthzSettings]:
    cfg = AuthzSettings(
        authz_mode="enforce",
        openfga_api_url=openfga_url,
        openfga_api_token=SecretStr("p0-sdk-local-dummy"),
        openfga_timeout_ms=5000,
    )
    async with OpenFgaClient(sdk_configuration(cfg)) as admin:
        store = await admin.create_store(CreateStoreRequest(name="room-membership-recovery"))
        admin.set_store_id(store.id)
        try:
            model = await admin.write_authorization_model(sdk_model())
            cfg.openfga_store_id = store.id
            cfg.openfga_model_id = model.authorization_model_id
            yield cfg
        finally:
            await admin.delete_store()


async def test_postgres_period_opens_only_after_real_openfga_recovers(
    live_config: AuthzSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        ctx = actor(lab, lab.tenant_a).context
        with lab.admin.begin() as admin:
            admin.execute(
                update(Tenant)
                .where(Tenant.id == ctx.tenant_id)
                .values(settings=with_feature({}, PROJECTS_ROOMS, True))
            )
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr("app.database.async_session", sessions)
        drain_sessions = platform_sessions("authz.outbox_drain", maker=sessions)
        bad_token = live_config.model_copy(update={"openfga_api_token": SecretStr("invalid-test")})
        try:
            async with open_client(live_config) as fga, open_client(bad_token) as rejected:
                await fga.write(
                    [RelationTuple(f"user:{ctx.user_id}", "member", f"organization:{ctx.org_id}")]
                )
                authz = AuthzService.from_settings(
                    fga, live_config, overlay=DbRevocationOverlay(drain_sessions)
                )
                # Creation authorization still checks the live store. Its tuple writes are
                # sent to the same server with an invalid credential, so both genuinely fail.
                with monkeypatch.context() as unavailable_writer:
                    unavailable_writer.setattr(fga, "write", rejected.write)
                    async with tenant_session(ctx, maker=sessions) as db:
                        receipt, created = await rooms.create(db, ctx, authz, None)
                assert created and receipt.permissions == []
                room_id = receipt.id
                obj = f"room:{room_id}"
                principal = Principal.for_user(ctx)
                assert not await authz.check(principal, "can_view", obj)
                periods = select(RoomMemberPeriod.joined_at).where(
                    RoomMemberPeriod.room_id == room_id, RoomMemberPeriod.user_id == ctx.user_id
                )
                async with drain_sessions() as db:
                    pending = list(
                        await db.scalars(
                            select(AuthzOutbox).where(AuthzOutbox.source_id == room_id)
                        )
                    )
                    assert len(pending) == 2
                    assert all(row.processed_at is None and row.attempts == 1 for row in pending)
                    assert (await db.scalars(periods)).all() == []
                    due = max(row.next_attempt_at for row in pending)
                await asyncio.sleep(max(0, (due - datetime.now(UTC)).total_seconds()) + 0.01)
                before = datetime.now(UTC)
                recovered = await jobs.drain_outbox(drain_sessions, fga, authz=authz)
                assert set(recovered.processed) == {row.id for row in pending}
                async with drain_sessions() as db:
                    [joined] = (await db.scalars(periods)).all()
                assert before <= joined <= datetime.now(UTC)
                assert await authz.check(principal, "can_view", obj)
        finally:
            await engine.dispose()
