from uuid import uuid4

import pytest

from app.config import settings
from app.credentials import rotation, tenant_encryption
from app.credentials.company_use import company_credential_usable
from app.credentials.registry import registry
from app.exceptions import AppError
from app.models.credential import Credential
from app.services.tenants.company_credentials import _check_key
from tests.sqlite_test_engine import TestSession
from tests.test_tenant_data_keys import _tenant


@pytest.mark.parametrize("enabled", [True, False])
async def test_company_search_key_sealing_and_rotation(db, monkeypatch, enabled):
    tenant = await _tenant(db)
    monkeypatch.setattr(settings, "tenant_data_keys_enabled", enabled)

    async def store(kind):
        row = Credential(
            id=uuid4(),
            tenant_id=tenant,
            scope="tenant",
            is_system=True,
            name=kind,
            definition_key=kind,
            status="active",
            is_shared=False,
        )
        await tenant_encryption.seal(row, {"api_key": "synthetic"}, db=db)
        db.add(row)
        await db.commit()
        return row

    key = await store("tavily")
    other = await store("openai")
    assert key.key_id.startswith("t:") == enabled
    assert not other.key_id.startswith("t:")
    assert not await company_credential_usable(
        db, key, tenant_id=tenant, user_id=uuid4(), org_id=uuid4()
    )
    if enabled:
        old = key.key_id
        await rotation.rotate_tenant_data_key(
            tenant_id=tenant, session_factory=TestSession, batch_size=3
        )
        await db.refresh(key)
        assert key.key_id != old
        await db.refresh(other)
        assert not other.key_id.startswith("t:")
    assert await tenant_encryption.open_payload(key, db=db) == {"api_key": "synthetic"}


def test_tavily_scope_and_fixed_destination():
    definition = registry.require("tavily")
    assert definition.scopes == ("tenant",) and definition.hosts == ("api.tavily.com",)
    for data in (
        {},
        {"api_key": " "},
        {"api_key": "key", "url": "https://example.org"},
        {"api_key": "a\nb"},
    ):
        with pytest.raises(AppError):
            _check_key(data)
