"""A committed room and live OpenFGA tuples still need a committed owner membership."""

import asyncio
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz import room_membership_drain
from app.authz.client import open_client
from app.authz.config import AuthzSettings
from app.authz.outbox import OutboxRun, process_outbox
from app.authz.principal import Principal
from app.authz.resource_lifecycle import LifecycleChange
from app.authz.revocation_overlay import DbRevocationOverlay
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.authz.service_core import AuthzDecisions
from app.authz.tuple_types import RelationTuple
from app.config import settings
from app.database import platform_sessions
from app.dependencies import get_db
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.services import rooms
from app.services.room_membership import confirm_room_members
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.openfga_fixture import openfga_url as openfga_url
from tests.authz.platform_tenant_suspension_native_fixture import _client
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.integration.test_room_membership_projection_recovery import live_config as live_config

pytestmark = pytest.mark.integration


async def test_keyed_create_waits_for_committed_owner_confirmation(
    raw_test_app: FastAPI, live_config: AuthzSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        ctx = actor(lab, lab.tenant_a).context
        with lab.admin.begin() as db:
            db.execute(
                update(Tenant)
                .where(Tenant.id == ctx.tenant_id)
                .values(settings=with_feature({}, PROJECTS_ROOMS, True))
            )
        engine = create_async_engine(async_url(lab.app_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr("app.database.async_session", sessions)
        monkeypatch.delitem(raw_test_app.dependency_overrides, get_db)
        workers = platform_sessions("authz.outbox_drain", maker=sessions)
        holding, release = asyncio.Event(), asyncio.Event()

        async def hold_before_commit(
            db: AsyncSession, room: Room, authz: AuthzDecisions, *, now: datetime | None = None
        ) -> bool:
            settled = await confirm_room_members(db, room, authz, now=now)
            assert settled
            holding.set()
            await release.wait()
            return settled

        monkeypatch.setattr(room_membership_drain, "confirm_room_members", hold_before_commit)
        try:
            async with (
                open_client(live_config) as fga,
                _client(raw_test_app, ctx.user_id, super_user=False) as client,
            ):
                await fga.write(
                    [RelationTuple(f"user:{ctx.user_id}", "member", f"organization:{ctx.org_id}")]
                )
                authz = AuthzService.from_settings(
                    fga, live_config, overlay=DbRevocationOverlay(workers)
                )
                monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: authz)

                async with asyncio.TaskGroup() as tasks:

                    async def deliver_then_start_worker(
                        change: LifecycleChange, decisions: AuthzDecisions
                    ) -> OutboxRun:
                        run = await process_outbox(workers, fga, ids=change.outbox_ids)
                        assert set(run.processed) == set(change.outbox_ids) and run.processed
                        # Seed content to detect a replay that bypasses membership confirmation.
                        async with workers() as seed:
                            room_id = await seed.scalar(
                                update(Room)
                                .where(Room.org_id == ctx.org_id, Room.user_id == ctx.user_id)
                                .values(
                                    name="Private fixture",
                                    purpose="Private purpose",
                                    response_mode="suggest",
                                )
                                .returning(Room.id)
                            )
                            assert room_id is not None
                            await seed.commit()
                        tasks.create_task(
                            room_membership_drain.drain_room_memberships(
                                workers, decisions, limit=1, room_ids=[room_id]
                            )
                        )
                        await holding.wait()
                        return run

                    monkeypatch.setattr(rooms, "apply_lifecycle", deliver_then_start_worker)
                    try:
                        body = {"request_id": str(uuid4())}
                        async with asyncio.timeout(8):
                            first = await client.post("/api/rooms", json=body)
                            assert holding.is_set()
                            assert first.status_code == 202, first.text
                            room_id = UUID(first.json()["id"])
                            assert await authz.check(
                                Principal.for_user(ctx), "can_view", f"room:{room_id}"
                            )
                            assert first.json()["projection_status"] == "pending"
                            assert first.json()["permissions"] == []
                            assert first.json()["name"] is None and first.json()["purpose"] is None
                            assert first.json()["response_mode"] == "mention_only"
                            replay = await client.post("/api/rooms", json=body)
                            assert replay.status_code == 202, replay.text
                            assert replay.json() == first.json()
                            hidden = await client.get(f"/api/rooms/{room_id}")
                            assert hidden.status_code == 404, hidden.text

                        periods = (
                            select(func.count())
                            .select_from(RoomMemberPeriod)
                            .where(
                                RoomMemberPeriod.room_id == room_id,
                                RoomMemberPeriod.user_id == ctx.user_id,
                            )
                        )
                        async with workers() as read:
                            assert await read.scalar(periods) == 0
                    finally:
                        release.set()

                ready = await client.post("/api/rooms", json=body)
                assert ready.status_code == 200, ready.text
                detail = ready.json()
                assert detail["id"] == str(room_id) and detail["projection_status"] == "confirmed"
                assert "can_view" in detail["permissions"] and detail["name"] == "Private fixture"
                assert (
                    detail["purpose"] == "Private purpose" and detail["response_mode"] == "suggest"
                )
                async with workers() as read:
                    assert await read.scalar(periods) == 1
                    assert (
                        await read.scalar(
                            select(func.count())
                            .select_from(AuditEvent)
                            .where(
                                AuditEvent.target_type == "room",
                                AuditEvent.action == "room.create",
                                AuditEvent.target_id == str(room_id),
                            )
                        )
                        == 1
                    )
        finally:
            await engine.dispose()
