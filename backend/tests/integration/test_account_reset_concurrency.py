import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.password import hash_password, verify_password
from app.config import settings
from app.exceptions import ConflictError
from app.models.user import User
from app.services import account_password_reset


async def test_a_reset_link_is_consumed_by_only_one_concurrent_request(
    monkeypatch: pytest.MonkeyPatch,
):
    engine = create_async_engine(settings.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    token = "ar_" + uuid4().hex
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 8110)})
    hashing = asyncio.Event()
    allow_hash = asyncio.Event()
    second_connected = asyncio.Event()
    first_pid: int | None = None
    second_pid: int | None = None
    run_sync = account_password_reset.run_sync

    async def wait_before_hash(function: Callable[[str], str], password: str) -> str:
        hashing.set()
        await allow_hash.wait()
        return await run_sync(function, password)

    monkeypatch.setattr(account_password_reset, "run_sync", wait_before_hash)

    async def confirm(password: str, *, first: bool) -> str:
        nonlocal first_pid, second_pid
        async with sessions() as db:
            pid = await db.scalar(text("SELECT pg_backend_pid()"))
            if first:
                first_pid = pid
            else:
                second_pid = pid
                second_connected.set()
            try:
                await account_password_reset.confirm_reset(db, token, password, request)
            except ConflictError as error:
                return error.code
            return "changed"

    try:
        async with sessions() as db, db.begin():
            user = User(
                name="Concurrent reset test",
                email=f"reset-race-{uuid4().hex}@example.com",
                hashed_password=hash_password("original password"),
                email_verified_at=datetime.now(UTC),
                password_reset_token=account_password_reset._digest(token),
                password_reset_expires_at=datetime.now(UTC) + timedelta(minutes=30),
            )
            db.add(user)
            await db.flush()
            user_id = user.id

        async with asyncio.timeout(60), asyncio.TaskGroup() as tasks:
            successful = tasks.create_task(confirm("winner's password", first=True))
            await hashing.wait()
            rejected = tasks.create_task(confirm("loser's password", first=False))
            await second_connected.wait()
            async with sessions() as monitor:
                deadline = asyncio.get_running_loop().time() + 30
                while not await monitor.scalar(
                    text("SELECT :holder = ANY(pg_blocking_pids(:waiter))"),
                    {"holder": first_pid, "waiter": second_pid},
                ):
                    if asyncio.get_running_loop().time() >= deadline:
                        pytest.fail("The second confirmation did not wait for the account lock")
                    await asyncio.sleep(0.05)
            allow_hash.set()
        assert successful.result() == "changed"
        assert rejected.result() == "password_reset_invalid"

        async with sessions() as db:
            current = await db.get(User, user_id)
            assert current is not None and current.hashed_password is not None
            assert verify_password("winner's password", current.hashed_password)
            assert current.session_version == 1
            assert current.password_reset_token is None
    finally:
        await engine.dispose()
