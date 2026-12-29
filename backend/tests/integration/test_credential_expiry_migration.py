"""Adding the date leaves existing encrypted connections usable and undated."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from alembic import command
from app.credentials import tenant_encryption
from app.credentials.boundary import open_values
from app.models.credential import Credential
from tests.authz.head_template_database import BACKEND, alembic_config
from tests.authz.i06_rls_lab import rls_lab

TARGET = "k01_credential_expiry"


def test_key_expiry_upgrade_preserves_existing_credentials() -> None:
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    target = ScriptDirectory.from_config(config).get_revision(TARGET)
    assert target and isinstance(target.down_revision, str)
    with rls_lab(revision=target.down_revision) as lab:
        rows = []
        for definition, field in (("openai", "api_key"), ("http_bearer", "token")):
            row = Credential(
                id=uuid4(),
                name=definition,
                scope="platform",
                definition_key=definition,
                status="active",
                is_system=True,
                is_shared=False,
            )
            data = {field: f"synthetic-{uuid4().hex}"}
            asyncio.run(tenant_encryption.seal(row, data))
            rows.append((row, data))
        with lab.admin.begin() as db:
            legacy = sa.Table("credentials", sa.MetaData(), autoload_with=db)
            assert "expires_on" not in legacy.c
            stamp = datetime.now(UTC).replace(tzinfo=None)
            for row, _ in rows:
                db.execute(
                    legacy.insert().values(
                        id=row.id,
                        name=row.name,
                        scope=row.scope,
                        definition_key=row.definition_key,
                        data_encrypted=row.data_encrypted,
                        key_id=row.key_id,
                        field_keys=row.field_keys,
                        is_system=True,
                        is_shared=False,
                        status="active",
                        created_at=stamp,
                        updated_at=stamp,
                    )
                )
        command.upgrade(alembic_config(lab.admin_url), TARGET)
        with Session(lab.admin) as db:
            for row, data in rows:
                current = db.get_one(Credential, row.id)
                assert current.expires_on is None
                assert current.data_encrypted == row.data_encrypted
                assert asyncio.run(open_values(current, "run")) == data
