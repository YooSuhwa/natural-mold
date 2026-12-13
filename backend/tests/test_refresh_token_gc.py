"""Refresh-token GC (ADR-016 §4.2 / HANDOFF #2a).

Without GC the ``refresh_tokens`` whitelist grows unbounded — one row
per rotation × user × lifetime. This module locks in the contract:
expired rows past the retention window go, everything else stays
(including revoked rows whose ``expires_at`` is still in the future, so
the replay-detection branch keeps classifying them).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.refresh_token import RefreshToken
from app.services.refresh_token_gc import gc_expired_refresh_tokens
from tests.conftest import TestSession, make_refresh_token, make_user


@pytest.mark.asyncio
async def test_gc_deletes_rows_past_retention_only() -> None:
    """Rows older than retention go; everything else stays.

    The cutoff is ``now - retention_days``. A row whose ``expires_at``
    is exactly at the cutoff (or after) MUST survive — the replay
    branch still needs to classify it on a presentation.
    """

    now = datetime.now(UTC)
    async with TestSession() as db:
        user = await make_user(db)
        old_revoked = await make_refresh_token(
            db, user.id, expires_at=now - timedelta(days=10), revoked=True
        )
        old_active = await make_refresh_token(db, user.id, expires_at=now - timedelta(days=10))
        recent_expired = await make_refresh_token(db, user.id, expires_at=now - timedelta(hours=12))
        future = await make_refresh_token(db, user.id, expires_at=now + timedelta(days=15))
        await db.commit()
        old_revoked_id = old_revoked.id
        old_active_id = old_active.id
        recent_id = recent_expired.id
        future_id = future.id

    async with TestSession() as db:
        deleted = await gc_expired_refresh_tokens(db, retention_days=1)
        assert deleted == 2

    async with TestSession() as db:
        remaining = {r.id for r in (await db.execute(select(RefreshToken))).scalars().all()}
        assert old_revoked_id not in remaining
        assert old_active_id not in remaining
        assert recent_id in remaining
        assert future_id in remaining


@pytest.mark.asyncio
async def test_gc_zero_retention_deletes_anything_expired() -> None:
    now = datetime.now(UTC)
    async with TestSession() as db:
        user = await make_user(db)
        await make_refresh_token(db, user.id, expires_at=now - timedelta(seconds=5))
        await make_refresh_token(db, user.id, expires_at=now + timedelta(days=1))
        await db.commit()

    async with TestSession() as db:
        deleted = await gc_expired_refresh_tokens(db, retention_days=0)
        assert deleted == 1


@pytest.mark.asyncio
async def test_gc_negative_retention_rejected() -> None:
    async with TestSession() as db:
        with pytest.raises(ValueError, match="retention_days must be >= 0"):
            await gc_expired_refresh_tokens(db, retention_days=-1)


@pytest.mark.asyncio
async def test_gc_returns_zero_when_nothing_to_delete() -> None:
    async with TestSession() as db:
        user = await make_user(db)
        await make_refresh_token(db, user.id, expires_at=datetime.now(UTC) + timedelta(days=30))
        await db.commit()

    async with TestSession() as db:
        assert await gc_expired_refresh_tokens(db, retention_days=1) == 0


@pytest.mark.asyncio
async def test_gc_handles_chain_links_via_set_null() -> None:
    """Deleting a row that a younger row's ``replaced_by_id`` points at
    must not violate the self-FK — ``ON DELETE SET NULL`` nulls the
    surviving link instead of cascading or raising.
    """

    now = datetime.now(UTC)
    async with TestSession() as db:
        user = await make_user(db)
        old = await make_refresh_token(
            db, user.id, expires_at=now - timedelta(days=10), revoked=True
        )
        survivor = await make_refresh_token(db, user.id, expires_at=now + timedelta(days=30))
        survivor.replaced_by_id = old.id
        await db.commit()
        survivor_id = survivor.id

    async with TestSession() as db:
        deleted = await gc_expired_refresh_tokens(db, retention_days=1)
        assert deleted == 1

    async with TestSession() as db:
        row = (
            await db.execute(select(RefreshToken).where(RefreshToken.id == survivor_id))
        ).scalar_one()
        assert row is not None


async def test_parent_survives_until_the_last_refresh_reference_is_gone():
    from app.models.login_session import LoginSession

    now = datetime.now(UTC)
    past = now - timedelta(days=4)
    async with TestSession() as db:
        user = await make_user(db)
        parent = LoginSession(user_id=user.id, expires_at=past, revoked_at=past)
        active = LoginSession(user_id=user.id, expires_at=now + timedelta(days=2))
        db.add_all([parent, active])
        await db.flush()
        older = await make_refresh_token(db, user.id, expires_at=past, revoked=True)
        latest = await make_refresh_token(
            db, user.id, expires_at=now - timedelta(hours=2), revoked=True
        )
        older.login_session_id = latest.login_session_id = parent.id
        await db.commit()
        assert await gc_expired_refresh_tokens(db, retention_days=1) == 1
    async with TestSession() as db:
        assert await db.get(LoginSession, parent.id)
        assert await gc_expired_refresh_tokens(db, retention_days=0) == 1
    async with TestSession() as db:
        assert await db.get(LoginSession, parent.id) is None
        assert await db.get(LoginSession, active.id) is not None
