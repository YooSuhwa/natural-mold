from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from alembic import command
from app.config import settings
from app.models.credential import Credential
from app.models.user import User
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab

REVISION = "gw04_connection_profiles"


def _legacy(db: Connection, tenant: UUID) -> tuple[UUID, UUID, set[UUID]]:
    org, user = uuid4(), uuid4()
    db.execute(
        sa.text(
            "INSERT INTO organizations (id,tenant_id,name,slug,status,settings,created_at,"
            "updated_at) VALUES (:id,:tenant,'o',:slug,'active','{}',now(),now())"
        ),
        {"id": org, "tenant": tenant, "slug": org.hex},
    )
    db.execute(sa.insert(User).values(id=user, name="Profile", email=f"{user}@example.test"))
    ids = set()
    for name in ("출장", "출장", "출장 2"):
        credential = uuid4()
        ids.add(credential)
        db.execute(
            sa.insert(Credential).values(
                id=credential,
                user_id=user,
                tenant_id=tenant,
                org_id=org,
                definition_key="http_bearer",
                name=name,
                data_encrypted="synthetic",
                key_id="fixture",
            )
        )
        for kind in ("tool", "mcp_server"):
            db.execute(
                sa.text(
                    "INSERT INTO resource_credential_bindings (id, org_id,tenant_id,user_id,"
                    "resource_type, resource_id,credential_id,created_at,updated_at) "
                    "VALUES (:id,:org,:tenant,:user,:kind,:resource,:credential,now(),now())"
                ),
                {
                    "id": uuid4(),
                    "org": org,
                    "tenant": tenant,
                    "user": user,
                    "kind": kind,
                    "resource": uuid4(),
                    "credential": credential,
                },
            )
    return org, user, ids


def _visible(db: Connection, tenant: UUID, expected: set[UUID]) -> None:
    db.execute(
        sa.text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": str(tenant)}
    )
    rows = db.execute(
        sa.text(
            "SELECT p.credential_id, p.label, count(DISTINCT b.resource_type) "
            "FROM connection_profiles p JOIN resource_credential_bindings b ON b.profile_id=p.id "
            "WHERE b.is_default AND p.credential_id=b.credential_id "
            "GROUP BY p.credential_id,p.label"
        )
    ).all()
    assert {cid for cid, _, count in rows if count == 2} == expected
    assert len({label for _, label, _ in rows}) == len(expected)


def test_existing_accounts_roundtrip_and_oauth_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    config = alembic_config(sa.make_url("postgresql://unused/unused"))
    step = ScriptDirectory.from_config(config).get_revision(REVISION)
    assert step and isinstance(step.down_revision, str)
    before = step.down_revision
    with rls_lab(revision=before) as lab:
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            org, user, first = _legacy(db, lab.tenant_a)
            _, _, second = _legacy(db, lab.tenant_b)
        app = sa.create_engine(lab.app_url)
        try:
            command.upgrade(config, REVISION)
            with app.begin() as db:
                _visible(db, lab.tenant_a, first)
                _visible(db, lab.tenant_b, second)
            command.downgrade(config, before)
            with lab.admin.begin() as db:
                ids = db.scalars(
                    sa.text("SELECT credential_id FROM resource_credential_bindings")
                ).all()
                assert set(ids) == first | second and len(ids) == 2 * len(first | second)
            command.upgrade(config, REVISION)
            with app.begin() as db:
                _visible(db, lab.tenant_a, first)
                db.execute(
                    sa.text(
                        "INSERT INTO credential_oauth_states (id,state_hash,user_id,redirect_uri,"
                        "profile_id,expires_at,created_at,origin) "
                        "SELECT gen_random_uuid(),:state,:user,:uri,p.id,"
                        "now()+interval '5 minutes',"
                        "now(),'connection' FROM connection_profiles p WHERE org_id=:org LIMIT 1"
                    ),
                    {
                        "state": uuid4().hex * 2,
                        "user": user,
                        "uri": "https://example.test/return",
                        "org": org,
                    },
                )
                count = sa.text(
                    "SELECT count(*) FROM credential_oauth_states WHERE origin='connection'"
                )
                assert db.scalar(count) == 1
                _visible(db, lab.tenant_b, second)
                assert db.scalar(count) == 0
            with pytest.raises(RuntimeError, match="Connection profiles"):
                command.downgrade(config, before)
        finally:
            app.dispose()
