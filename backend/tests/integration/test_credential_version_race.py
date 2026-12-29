"""Two editors reading an undated credential must not overwrite one another."""

from __future__ import annotations

import asyncio
from datetime import date
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.authz.platform_scope import PlatformScope
from app.credentials import service
from app.credentials.creation import CredentialCreation
from app.credentials.mutation_scope import CredentialPatch
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.models.user import User
from app.services.tenants.versioning import etag
from tests.authz.i06_rls_lab import async_url, rls_lab


def test_two_operators_cannot_save_different_dates_against_the_same_version() -> None:
    with rls_lab() as lab:
        asyncio.run(_concurrent_edits(async_url(lab.admin_url)))


async def _concurrent_edits(url: str) -> None:
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    operators = (uuid4(), uuid4())
    try:
        async with sessions.begin() as db:
            for actor in operators:
                db.add(
                    User(
                        id=actor,
                        email=f"expiry-{actor.hex}@example.test",
                        name="운영자",
                        hashed_password="fixture",
                        is_super_user=True,
                    )
                )
            saved = await service.create(
                db,
                CredentialCreation("openai", "업무 요약", {"api_key": "synthetic-secret"}),
                PlatformScope(),
                operator_id=operators[0],
            )
        barrier = asyncio.Barrier(2)
        dates = (date(2042, 12, 10), date(2042, 12, 11))

        async def edit(index: int) -> str:
            try:
                async with sessions.begin() as db:
                    earlier = await db.get_one(Credential, saved.id)
                    assert earlier.expires_on is None
                    displayed = etag(earlier.updated_at)
                    await barrier.wait()
                    await service.update(
                        db,
                        CredentialPatch(saved.id, operators[index], expires_on=dates[index]),
                        PlatformScope(),
                        if_match=displayed,
                    )
            except AppError as error:
                assert error.status == 409 and error.code == "stale_version"
                return "stale"
            return "saved"

        async with asyncio.timeout(60):
            outcome = await asyncio.gather(edit(0), edit(1))
        assert sorted(outcome) == ["saved", "stale"]
        winner = outcome.index("saved")
        async with sessions() as db:
            current = await db.get_one(Credential, saved.id)
            assert current.expires_on == dates[winner]
            assert current.updated_at > saved.updated_at
            log = (
                await db.scalars(
                    select(CredentialAuditLog).where(
                        CredentialAuditLog.credential_id == saved.id,
                        CredentialAuditLog.action == "update",
                    )
                )
            ).one()
            assert log.actor_user_id == operators[winner]
            assert (log.log_metadata or {})["expires_on"] == dates[winner].isoformat()
    finally:
        await engine.dispose()
