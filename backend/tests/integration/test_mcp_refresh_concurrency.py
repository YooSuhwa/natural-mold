"""1-3 on real PostgreSQL transactions: a token refresh runs in its own transaction.

* 1-A6b: two requests refresh the same expired credential at once. The provider is called
  once (row lock + expiry re-check) and both requests use the new token.
* 1-A5c: the refresh committed even though the request transaction rolled back; the next
  request uses the stored token without refreshing.
* A held row lock ends as ``transient`` after ``lock_timeout``; the request's own
  foreign-key inserts and an MCP probe's scope check do not block the refresh.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.authz.mcp_probe_scope import require_mcp_probe_scope
from app.credentials import oauth_refresh, tenant_encryption
from app.credentials import service as credential_service
from app.credentials.mutation_scope import CredentialPatch
from app.credentials.registry import registry
from app.dependencies import CurrentUser
from app.mcp import auth as mcp_auth
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.user import User
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)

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
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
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
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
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
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(oauth_refresh, "_LOCK_TIMEOUT", "300ms")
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
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(oauth_refresh, "_LOCK_TIMEOUT", "1s")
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


async def test_the_probes_scope_check_does_not_hold_back_the_probes_own_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1-3: discovery and the health check validate the credential, then resolve its auth in
    the same transaction. The refresh, in its own transaction, does not wait for the
    request's lock (it would end ``transient`` on every probe of an expired token), and the
    credential still cannot be deleted while the probe runs."""
    sessions, engine = _postgres()
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(oauth_refresh, "_LOCK_TIMEOUT", "1s")
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)
        server = McpServer(
            user_id=user_id,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            is_system=False,
            name="Confluence",
            url="https://mcp.example/mcp",
            credential_id=credential_id,
        )
        async with sessions() as db:
            assert await require_mcp_probe_scope(db, server, credential_id) is not None
            resolved = await mcp_auth.resolve_mcp_auth(
                db, credential_id=credential_id, user_id=user_id
            )
            async with sessions() as other:
                await other.execute(text("SET LOCAL lock_timeout = '300ms'"))
                with pytest.raises(DBAPIError) as waiting:
                    await other.execute(delete(Credential).where(Credential.id == credential_id))
                assert getattr(waiting.value.orig, "sqlstate", None) == "55P03"
                await other.rollback()
            await db.rollback()
        assert resolved.headers == {"Authorization": "Bearer fresh"}
        assert calls == ["refresh-1"]
    finally:
        await engine.dispose()


async def test_a_refresh_and_the_auth_needed_mark_keep_the_connection_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-5: a run pins its connections by ``connection_revision``. Another run's refresh
    and the ``auth_needed`` mark of a refused token keep it; any other write moves it. The
    kept revision is still ``updated_at``, which the previous release pins, so a pin either
    release writes after the refresh matches."""
    from app.agent_runtime import mcp_auth_context
    from app.agent_runtime.mcp_auth_context import McpAuthContext

    sessions, engine = _postgres()
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(mcp_auth_context, "async_session", sessions)

    async def stored(credential_id: uuid.UUID) -> Credential:
        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None
            return row

    try:
        user_id, credential_id = await _seed(sessions)
        _provider(monkeypatch)
        before = await stored(credential_id)
        async with sessions() as db:
            resolved = await mcp_auth.resolve_mcp_auth(
                db, credential_id=credential_id, user_id=user_id
            )
            assert resolved.headers == {"Authorization": "Bearer fresh"}
            await db.rollback()
        refreshed = await stored(credential_id)
        assert refreshed.updated_at == before.updated_at
        assert refreshed.connection_kept_at is not None
        assert refreshed.connection_kept_at > before.updated_at
        assert refreshed.connection_revision == before.connection_revision
        assert refreshed.connection_revision == refreshed.updated_at.isoformat()

        await mcp_auth_context.mark_credential_auth_needed(
            McpAuthContext(
                server_url="",
                server_name="Confluence",
                server_id=None,
                credential_id=str(credential_id),
                credential_mode="per_user",
                fixable_by="me",
                connect_kind="oauth",
                granted_scope=None,
                conversation_id=None,
                run_source=None,
                tenant_id=str(TEST_TENANT_ID),
            )
        )
        marked = await stored(credential_id)
        assert marked.status == "auth_needed" and marked.updated_at == before.updated_at
        assert marked.connection_kept_at is not None
        assert marked.connection_kept_at > refreshed.connection_kept_at
        assert marked.connection_revision == before.connection_revision
        assert marked.connection_revision == marked.updated_at.isoformat()

        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None
            row.name = "Confluence (work)"
            await db.commit()
        renamed = await stored(credential_id)
        assert renamed.connection_revision == renamed.updated_at.isoformat()
        assert renamed.connection_revision != before.connection_revision
    finally:
        await engine.dispose()


def _marked(credential_id: uuid.UUID) -> Any:
    from app.agent_runtime.mcp_auth_context import McpAuthContext

    return McpAuthContext(
        server_url="",
        server_name="Confluence",
        server_id=None,
        credential_id=str(credential_id),
        credential_mode="per_user",
        fixable_by="me",
        connect_kind="oauth",
        granted_scope=None,
        conversation_id=None,
        run_source=None,
        tenant_id=str(TEST_TENANT_ID),
    )


async def test_a_write_that_does_not_know_the_revision_columns_moves_the_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-5 during a rolling deploy or after a rollback: the previous release (or raw SQL)
    reconnects a credential this release refreshed, writing ``updated_at`` but not
    ``connection_kept_at``. The revision becomes that write's ``updated_at`` (a run pinned
    on the old connection stops), and a later ``auth_needed`` mark keeps the new one."""
    from app.agent_runtime import mcp_auth_context

    sessions, engine = _postgres()
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(mcp_auth_context, "async_session", sessions)

    async def stored(credential_id: uuid.UUID) -> Credential:
        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None
            return row

    try:
        user_id, credential_id = await _seed(sessions)
        _provider(monkeypatch)
        before = await stored(credential_id)
        async with sessions() as db:
            await mcp_auth.resolve_mcp_auth(db, credential_id=credential_id, user_id=user_id)
            await db.rollback()
        refreshed = await stored(credential_id)
        assert refreshed.updated_at == before.updated_at
        assert refreshed.connection_kept_at is not None
        assert refreshed.connection_revision == before.connection_revision

        async with sessions() as db:
            await db.execute(
                text(
                    "UPDATE credentials SET status = 'active', "
                    "updated_at = (now() AT TIME ZONE 'utc') WHERE id = :id"
                ).bindparams(bindparam("id", type_=Credential.__table__.c.id.type)),
                {"id": credential_id},
            )
            await db.commit()
        reconnected = await stored(credential_id)
        assert reconnected.connection_kept_at == refreshed.connection_kept_at
        assert reconnected.connection_revision == reconnected.updated_at.isoformat()
        assert reconnected.connection_revision != before.connection_revision

        await mcp_auth_context.mark_credential_auth_needed(_marked(credential_id))
        marked = await stored(credential_id)
        assert marked.status == "auth_needed" and marked.updated_at == reconnected.updated_at
        assert marked.connection_revision == reconnected.connection_revision
    finally:
        await engine.dispose()


async def test_an_auth_needed_mark_waiting_on_a_refresh_keeps_the_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mark's UPDATE waits for the refresh's row lock and then reads the refreshed row:
    both keep the revision, and the row ends ``auth_needed`` with the keep intact."""
    from app.agent_runtime import mcp_auth_context

    sessions, engine = _postgres()
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(mcp_auth_context, "async_session", sessions)
    try:
        user_id, credential_id = await _seed(sessions)
        calls = _provider(monkeypatch)
        async with sessions() as db:
            before = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert before is not None

        async def refresh() -> None:
            async with sessions() as db:
                await mcp_auth.resolve_mcp_auth(db, credential_id=credential_id, user_id=user_id)
                await db.rollback()

        async def mark() -> None:
            async with asyncio.timeout(30):
                while not calls:  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
            await mcp_auth_context.mark_credential_auth_needed(_marked(credential_id))

        await asyncio.gather(refresh(), mark())
        async with sessions() as db:
            row = await db.scalar(select(Credential).where(Credential.id == credential_id))
            assert row is not None
        assert calls == ["refresh-1"]
        assert row.status == "auth_needed"
        assert row.updated_at == before.updated_at and row.connection_kept_at is not None
        assert row.connection_revision == before.connection_revision
    finally:
        await engine.dispose()


_GOOGLE_VALUES = {
    "access_token": "old",
    "refresh_token": "refresh-1",
    "client_id": "client-1",
    "client_secret": "client-secret-1",
    "expires_at": time.time() - 100,
}


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://issuer.example/token")
    return httpx.HTTPStatusError(
        f"{code} from provider", request=request, response=httpx.Response(code, request=request)
    )


@pytest.mark.parametrize("outcome", ["ok", "refused", "transient"])
@pytest.mark.parametrize("change", ["disabled", None], ids=["turned_off", "unchanged"])
@pytest.mark.parametrize("definition_key", ["mcp_oauth2", "google_workspace_oauth2"])
async def test_a_refresh_waiting_on_the_users_turn_off_does_not_turn_it_back_on(
    monkeypatch: pytest.MonkeyPatch, definition_key: str, change: str | None, outcome: str
) -> None:
    """The request read the connection ``active``; the user's save turning it off holds the
    row lock, and the refresh waits on it. After the lock the refresh sees ``disabled``: no
    provider call, the status stays, no value comes back. Unchanged (the holder only locks),
    the refresh runs once."""
    sessions, engine = _postgres()
    monkeypatch.setattr(oauth_refresh, "async_session", sessions)
    monkeypatch.setattr(oauth_refresh, "_LOCK_TIMEOUT", "30s")
    try:
        user_id, credential_id = await _seed(sessions)
        calls: list[str] = []
        if definition_key != "mcp_oauth2":
            async with sessions() as db:
                row = await db.get_one(Credential, credential_id)
                row.definition_key = definition_key
                await tenant_encryption.seal(row, dict(_GOOGLE_VALUES), db=db)
                await db.commit()

        async def provider(credentials: dict[str, Any]) -> dict[str, Any]:
            calls.append(str(credentials.get("refresh_token")))
            if outcome != "ok":
                raise _status_error(400 if outcome == "refused" else 503)
            return {"access_token": "fresh", "expires_at": time.time() + 3600}

        monkeypatch.setattr(registry.require(definition_key), "pre_authentication", provider)

        async def attempt() -> oauth_refresh.ResolvedOAuthCredential:
            async with sessions() as db:
                credential = await db.get_one(Credential, credential_id)
                assert credential.status == "active"
                return await oauth_refresh.resolve_oauth_credential(db, credential)

        async with sessions() as owner:
            if change is not None:
                saved = await credential_service.update(
                    owner,
                    CredentialPatch(
                        credential_id=credential_id, actor_user_id=user_id, status="disabled"
                    ),
                    unit_context(user_id),
                )
                assert saved.status == change
            else:
                await owner.execute(
                    select(Credential).where(Credential.id == credential_id).with_for_update()
                )
            task = asyncio.create_task(attempt())
            waited = False
            for _ in range(200):
                await asyncio.sleep(0.025)
                await owner.execute(text("SELECT pg_stat_clear_snapshot()"))
                waited = bool(
                    await owner.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE datname = "
                            "current_database() AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                        )
                    )
                )
                if waited:
                    break
            await owner.commit()
            resolved = await task
        async with sessions() as db:
            row = await db.get_one(Credential, credential_id)
        assert waited
        if change is not None:
            assert (len(calls), row.status, resolved.values) == (0, change, None)
            return
        assert len(calls) == 1
        expected = {"ok": "active", "refused": "auth_needed", "transient": "active"}[outcome]
        assert row.status == expected
        assert (resolved.values is not None) == (outcome == "ok")
    finally:
        await engine.dispose()
