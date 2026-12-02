"""An SSO group join updates the tenant's Rooms on the non-owner application role."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from app.auth.sso.membership import Join, ensure_membership
from app.authz import runtime
from app.authz.outbox import process_outbox
from app.authz.room_membership_drain import drain_room_memberships
from app.authz.service import AuthzService
from app.config import settings
from app.database import bind_identity, platform_sessions, tenant_session
from app.models.authz import AuthzOutbox, ResourceGrant
from app.models.organization import Tenant, TenantMember
from app.models.organization_group import Group
from app.models.organization_identity import SsoConnection
from app.models.room import Room, RoomMemberPeriod
from app.models.user import User
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.rooms.member_period_fixture import Projection


async def test_mapped_sso_group_joins_only_its_room_then_restores_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    with rls_lab() as lab:
        owner = actor(lab, lab.tenant_a).context
        newcomer = actor(lab, lab.tenant_b).context
        group_id, connection_id = uuid4(), uuid4()
        target_room, foreign_room = uuid4(), uuid4()
        owner_ref, newcomer_ref = f"user:{owner.user_id}", f"user:{newcomer.user_id}"
        projected = Projection(visible={owner_ref, newcomer_ref})
        authz = AuthzService(projected, mode="enforce")
        monkeypatch.setattr(runtime, "_current", authz)
        scope = {"tenant_id": owner.tenant_id, "org_id": owner.org_id}
        with lab.admin.begin() as admin:
            for room_id, context in ((target_room, owner), (foreign_room, newcomer)):
                admin.execute(
                    sa.insert(Room).values(
                        id=room_id,
                        user_id=context.user_id,
                        org_id=context.org_id,
                        tenant_id=context.tenant_id,
                    )
                )
            admin.execute(sa.insert(Group).values(id=group_id, name="Editors", **scope))
            # The returning account already belongs to the company. Its direct share
            # is retained but cannot be projected until the SSO mapping admits it.
            admin.execute(
                sa.insert(TenantMember).values(tenant_id=owner.tenant_id, user_id=newcomer.user_id)
            )
            admin.execute(
                sa.insert(ResourceGrant).values(
                    resource_type="room",
                    resource_id=target_room,
                    relation="editor",
                    principal_type="user",
                    principal_id=newcomer.user_id,
                    **scope,
                )
            )
            admin.execute(
                sa.insert(ResourceGrant).values(
                    resource_type="room",
                    resource_id=target_room,
                    relation="member",
                    principal_type="group",
                    principal_id=group_id,
                    **scope,
                )
            )
            admin.execute(
                sa.insert(SsoConnection).values(
                    id=connection_id,
                    tenant_id=owner.tenant_id,
                    status="active",
                    issuer="https://idp.example.test",
                    jit_enabled=True,
                    group_role_mapping={
                        "Editors": {"org_id": str(owner.org_id), "group_id": str(group_id)}
                    },
                )
            )
        engine = create_async_engine(async_url(lab.app_url))
        maker = async_sessionmaker(engine, expire_on_commit=False)
        sessions = platform_sessions("authz.outbox_drain", maker=maker)
        try:
            async with tenant_session(None, maker=maker) as db:
                await bind_identity(db)
                assert await db.scalar(
                    sa.text(
                        "SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles "
                        "WHERE rolname = current_user"
                    )
                )
                user = await db.get(User, newcomer.user_id)
                company = await db.get(Tenant, owner.tenant_id)
                connection = await db.get(SsoConnection, connection_id)
                assert user is not None and company is not None and connection is not None
                assert list(await db.scalars(sa.select(Room.id))) == []
                request = Request({"type": "http", "headers": []})
                await ensure_membership(
                    Join(db, request, company, user), connection, ("Editors",), may_join=True
                )
                assert list(await db.scalars(sa.select(Room.id))) == []
                assert await db.scalar(sa.text("SELECT current_setting('app.scope')")) == "identity"
                await db.commit()
            with lab.admin.connect() as admin:
                writes = admin.scalars(
                    sa.select(AuthzOutbox.tuple).where(AuthzOutbox.op == "write")
                ).all()
                assert {
                    "object": f"room:{target_room}",
                    "relation": "editor",
                    "user": f"user:{newcomer.user_id}",
                } in writes
                assert {
                    "object": f"group:{group_id}",
                    "relation": "member",
                    "user": newcomer_ref,
                } in writes
                assert admin.scalar(sa.select(sa.func.count()).select_from(RoomMemberPeriod)) == 0
                assert list(
                    admin.scalars(sa.select(Room.id).where(Room.membership_check_at.is_not(None)))
                ) == [target_room]

            assert not projected.checks
            waiting_at = datetime.now(UTC)
            assert await drain_room_memberships(sessions, authz, now=waiting_at) == 1
            with lab.admin.connect() as admin:
                assert admin.scalar(sa.select(sa.func.count()).select_from(RoomMemberPeriod)) == 0
            delivered = await process_outbox(sessions, projected, now=waiting_at)
            assert delivered.processed and not delivered.failed and not delivered.deferred
            assert (newcomer_ref, "editor", f"room:{target_room}") in projected.tuples
            assert (newcomer_ref, "member", f"group:{group_id}") in projected.tuples
            confirmed_at = waiting_at + timedelta(minutes=1)
            projected.checks.clear()
            assert await drain_room_memberships(sessions, authz, now=confirmed_at) == 1
            assert {(q.user, q.relation, q.object) for q in projected.checks} == {
                (user, "can_view", f"room:{target_room}") for user in (owner_ref, newcomer_ref)
            }
            with lab.admin.connect() as admin:
                assert set(
                    admin.execute(
                        sa.select(
                            RoomMemberPeriod.room_id,
                            RoomMemberPeriod.user_id,
                            RoomMemberPeriod.joined_at,
                        )
                    )
                ) == {
                    (target_room, owner.user_id, confirmed_at),
                    (target_room, newcomer.user_id, confirmed_at),
                }
        finally:
            await engine.dispose()
