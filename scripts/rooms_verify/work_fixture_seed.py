"""Bootstrap ordinary accounts and an explicitly priced scripted model in the private lane."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.password import hash_password
from app.authz.client import open_client
from app.authz.tuple_snapshot import load_snapshot
from app.authz.tuples import expected_tuples
from app.config import settings
from app.feature_settings import PROJECTS_ROOMS, ROOM_OFFICE, with_feature
from app.models.model import Model
from app.models.organization import (
    Organization,
    OrganizationMember,
    OrganizationRoleGrant,
    Tenant,
    TenantMember,
)
from app.models.user import User
from app.seed.e2e_scripted_model import E2E_SCRIPTED_MODEL_NAME, E2E_SCRIPTED_PROVIDER


@dataclass(frozen=True, slots=True)
class FixtureIdentities:
    tenant_id: UUID
    org_id: UUID
    other_org_id: UUID
    model_id: UUID
    accounts: dict[str, dict[str, str]] = field(repr=False)


def _isolated_admin(api_base: str) -> URL:
    app = make_url(settings.database_url)
    admin = make_url(os.environ["ROOMS_FIXTURE_ADMIN_URL"])
    local = {"127.0.0.1", "localhost", "::1"}
    socket = admin.query.get("host")
    if not (
        admin.get_backend_name() == app.get_backend_name() == "postgresql"
        and isinstance(socket, str)
        and Path(socket).match("/tmp/moldy-agui-pg-*/sock")  # noqa: S108
        and admin.database == app.database == f"moldy_e2e_scripted_agui_{app.port}"
        and admin.query.get("port") == str(app.port)
        and admin.username == "moldy_gate_admin"
        and app.username == "moldy_gate_web"
        and app.host in local
        and urlsplit(api_base).hostname in local
        and urlsplit(settings.openfga_api_url).hostname in local
        and settings.authz_mode == "enforce"
        and settings.db_rls_enabled
        and settings.e2e_scripted_model_enabled
    ):
        raise ValueError("Rooms work fixtures require the private scripted PostgreSQL/OpenFGA lane")
    return admin.set(drivername="postgresql+asyncpg")


async def _seed_identities(db: AsyncSession, *, office: bool) -> FixtureIdentities:
    tenant, org, other_org = uuid4(), uuid4(), uuid4()
    features = with_feature({}, PROJECTS_ROOMS, True)
    db.add(
        Tenant(
            id=tenant,
            name="업무 검수 회사",
            slug=f"rooms-{tenant.hex}",
            secrets_namespace=f"tenants/{tenant}",
            settings=with_feature(features, ROOM_OFFICE, True) if office else features,
        )
    )
    await db.flush()
    for org_id, default in ((org, True), (other_org, False)):
        db.add(
            Organization(
                id=org_id,
                tenant_id=tenant,
                name="기획 조직" if default else "연구 조직",
                slug=f"work-{org_id.hex}",
                is_default=default,
                settings=features,
            )
        )
    await db.flush()
    accounts = {}
    for key, name in (
        ("manager", "담당자"),
        ("requester", "요청자"),
        ("outsider", "다른 구성원"),
    ):
        uid = uuid4()
        email = f"rooms-{uid.hex}@example.org"
        password = token_urlsafe(24)
        accounts[key] = {
            "id": str(uid),
            "email": email,
            "password": password,
            "name": name,
        }
        db.add(
            User(
                id=uid,
                name=name,
                display_name=name,
                email=email,
                hashed_password=hash_password(password),
                is_super_user=False,
                is_active=True,
                email_verified_at=datetime.now(UTC),
                last_active_org_id=org,
            )
        )
    await db.flush()
    user_ids = [UUID(account["id"]) for account in accounts.values()]
    db.add_all(TenantMember(tenant_id=tenant, user_id=uid) for uid in user_ids)
    await db.flush()
    db.add_all(
        OrganizationMember(tenant_id=tenant, org_id=org_id, user_id=uid)
        for org_id in (org, other_org)
        for uid in user_ids
    )
    await db.flush()
    manager = UUID(accounts["manager"]["id"])
    db.add(
        OrganizationRoleGrant(
            tenant_id=tenant,
            org_id=org,
            principal_type="user",
            principal_id=manager,
            role="admin",
            granted_by=manager,
        )
    )
    model = (
        await db.scalars(
            select(Model).where(
                Model.provider == E2E_SCRIPTED_PROVIDER,
                Model.model_name == E2E_SCRIPTED_MODEL_NAME,
                Model.tenant_id.is_(None),
                Model.is_visible.is_(True),
                Model.kind == "chat",
            )
        )
    ).one()
    model.cost_per_input_token = Decimal("0.00001")
    model.cost_per_output_token = Decimal("0.00002")
    await db.flush()
    return FixtureIdentities(tenant, org, other_org, model.id, accounts)


async def seed_identities(api_base: str, *, office: bool = False) -> FixtureIdentities:
    engine = create_async_engine(_isolated_admin(api_base))
    try:
        async with async_sessionmaker(engine).begin() as db:
            identities = await _seed_identities(db, office=office)
            snap = await load_snapshot(db, tenant_id=identities.tenant_id)
            tuples = expected_tuples(snap, now=datetime.now(UTC))
    finally:
        await engine.dispose()
    async with open_client(settings) as client:
        await client.write(tuples)
    return identities
