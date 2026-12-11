"""1-3 on real PostgreSQL transactions: a token refresh runs in its own transaction.

* 1-A6b: two requests refresh the same expired credential at once. The provider is called
  once (row lock + expiry re-check) and both requests use the new token.
* 1-A5c: the refresh committed even though the request transaction rolled back; the next
  request uses the stored token without refreshing.
* A held row lock ends as ``transient`` after ``lock_timeout``; the request's own
  foreign-key inserts do not block the refresh.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.credentials import service as credential_service
from app.credentials import tenant_encryption
from app.credentials.registry import registry
from app.dependencies import CurrentUser
from app.mcp import auth as mcp_auth
from app.models.credential import Credential
from app.models.user import User
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope

pytestmark = pytest.mark.integration


def _postgres() -> tuple[async_sessionmaker[AsyncSession], AsyncEngine]:
    raw_url = os.environ.get("INTEGRATION_DATABASE_URL")
    if not raw_url:
        pytest.skip("INTEGRATION_DATABASE_URL is required")
    parsed = make_url(raw_url)
    if not (parsed.database or "").startswith("moldy_pg_lane_"):
        pytest.fail("refresh concurrency requires a disposable PostgreSQL lane")
    engine = create_async_engine(parsed.set(drivername="postgresql+asyncpg"))
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False), engine


async def _seed(sessions: async_sessionmaker[AsyncSession]) -> tuple[uuid.UUID, uuid.UUID]:
    user_id = uuid.uuid4()
    async with sessions() as db:
        email = f"refresh-{user_id.hex}@test.local"
        db.add(User(id=user_id, email=email, name="R", hashed_password="h"))
        await db.flush()
        await ensure_unit_scope(
            db, CurrentUser(id=user_id, email=f"{user_id}@fixture.local", name="Refresh")
        )
        credential = Credential(
            user_id=user_id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            scope="personal",
            definition_key="mcp_oauth2",
            name="Confluence",
            data_encrypted="x",
            key_id="k1",
        )
        db.add(credential)
        await db.flush()
        await tenant_encryption.seal(
            credential,
            {
                "access_token": "old",
                "refresh_token": "refresh-1",
                "expires_at": time.time() - 100,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
            db=db,
        )
        await db.commit()
        return user_id, credential.id


def _provider(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        await asyncio.sleep(0.3)
        return {
            "access_token": "fresh",
            "refresh_token": "refresh-2",
            "expires_at": time.time() + 3600,
        }

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    return calls


async def test_two_requests_refresh_once_and_both_use_the_new_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, engine = _postgres()
    monkeypatch.setattr(mcp_auth, "async_session", sessions)
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)

        async def request() -> mcp_auth.ResolvedMcpAuth:
            async with sessions() as db:
                resolved = await mcp_auth.resolve_mcp_auth(
                    db, credential_id=credential_id, user_id=user_id
                )
                await db.rollback()
                return resolved

        first, second = await asyncio.gather(request(), request())
        assert calls == ["refresh-1"]
        assert first.headers == second.headers == {"Authorization": "Bearer fresh"}
    finally:
        await engine.dispose()


async def test_the_refresh_survives_the_requests_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, engine = _postgres()
    monkeypatch.setattr(mcp_auth, "async_session", sessions)
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)
        async with sessions() as db:
            resolved = await mcp_auth.resolve_mcp_auth(
                db, credential_id=credential_id, user_id=user_id
            )
            assert resolved.headers == {"Authorization": "Bearer fresh"}
            await db.rollback()
        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None and row.status == "active"
            stored = await tenant_encryption.open_payload(row, db=db)
            assert stored["refresh_token"] == "refresh-2"
            again = await mcp_auth.resolve_mcp_auth(
                db, credential_id=credential_id, user_id=user_id
            )
        assert again.headers == {"Authorization": "Bearer fresh"}
        assert calls == ["refresh-1"]
    finally:
        await engine.dispose()


async def test_a_held_row_lock_ends_as_transient_without_calling_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refresh waits ``lock_timeout`` at most, then answers ``transient`` (503)."""
    sessions, engine = _postgres()
    monkeypatch.setattr(mcp_auth, "async_session", sessions)
    monkeypatch.setattr(mcp_auth, "_LOCK_TIMEOUT", "300ms")
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)
        async with sessions() as holder:
            await holder.execute(
                select(Credential).where(Credential.id == credential_id).with_for_update()
            )
            async with sessions() as db:
                resolved = await mcp_auth.resolve_mcp_auth(
                    db, credential_id=credential_id, user_id=user_id
                )
            await holder.rollback()
        assert resolved.status == "transient" and calls == []
        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None and row.status == "active"
    finally:
        await engine.dispose()


async def test_the_requests_own_foreign_key_insert_does_not_block_the_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row inserted in the request that references the credential holds KEY SHARE on it;
    the refresh locks with NO KEY UPDATE and does not wait for the request to end."""
    sessions, engine = _postgres()
    monkeypatch.setattr(mcp_auth, "async_session", sessions)
    monkeypatch.setattr(mcp_auth, "_LOCK_TIMEOUT", "1s")
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)
        async with sessions() as db:
            await credential_service.write_audit_log(
                db,
                credential_id=credential_id,
                actor_user_id=user_id,
                action="use",
                source="runtime",
            )
            await db.flush()
            resolved = await mcp_auth.resolve_mcp_auth(
                db, credential_id=credential_id, user_id=user_id
            )
            await db.rollback()
        assert resolved.headers == {"Authorization": "Bearer fresh"}
        assert calls == ["refresh-1"]
    finally:
        await engine.dispose()
