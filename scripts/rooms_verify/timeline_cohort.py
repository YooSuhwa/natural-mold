"""Create the ordinary accounts and product resources used by the two-replica Rooms trials."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from secrets import token_urlsafe
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from app.auth.password import hash_password
from app.authz.client import open_client
from app.authz.tuple_snapshot import load_snapshot
from app.authz.tuples import expected_tuples
from app.config import settings
from app.models.organization import OrganizationMember, TenantMember
from app.models.user import User
from room_http import checked, give, login
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from work_fixture_seed import _isolated_admin
from work_fixtures import build_fixture

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


@dataclass(frozen=True, slots=True)
class CohortReader:
    user_id: UUID
    tenant_id: UUID
    org_id: UUID
    agent_id: UUID
    room_id: UUID
    conversation_id: UUID
    _clients: tuple[httpx.AsyncClient, httpx.AsyncClient] = field(repr=False)

    def client(self, replica: int) -> httpx.AsyncClient:
        return self._clients[replica]


@dataclass(frozen=True, slots=True)
class TimelineCohort:
    shared_room_id: UUID
    sharded_room_ids: tuple[UUID, ...]
    agent_id: UUID
    readers: tuple[CohortReader, ...]
    control: CohortReader
    other_tenant: CohortReader
    _manager_clients: tuple[httpx.AsyncClient, httpx.AsyncClient] = field(repr=False)

    def manager(self, replica: int) -> httpx.AsyncClient:
        return self._manager_clients[replica]


async def _accounts(fixture: WorkFixture, reader_count: int) -> list[dict[str, str]]:
    engine = create_async_engine(_isolated_admin(fixture.api_base))
    accounts = []
    try:
        async with async_sessionmaker(engine).begin() as db:
            for index in range(reader_count + 1):
                uid = uuid4()
                name = f"룸 독자 {index + 1}"
                email = f"rooms-{uid.hex}@example.org"
                password = token_urlsafe(24)
                accounts.append(
                    {"id": str(uid), "name": name, "email": email, "password": password}
                )
                db.add(
                    User(
                        id=uid,
                        name=name,
                        display_name=name,
                        email=email,
                        hashed_password=await asyncio.to_thread(hash_password, password),
                        is_super_user=False,
                        is_active=True,
                        email_verified_at=datetime.now(UTC),
                        last_active_org_id=fixture.org_id,
                    )
                )
            await db.flush()
            user_ids = [UUID(account["id"]) for account in accounts]
            db.add_all(TenantMember(tenant_id=fixture.tenant_id, user_id=uid) for uid in user_ids)
            await db.flush()
            db.add_all(
                OrganizationMember(tenant_id=fixture.tenant_id, org_id=fixture.org_id, user_id=uid)
                for uid in user_ids
            )
            await db.flush()
            snapshot = await load_snapshot(db, tenant_id=fixture.tenant_id)
            tuples = expected_tuples(snapshot, now=datetime.now(UTC))
        async with open_client(settings) as fga:
            for group in batched(tuples, 75):
                await fga.write(group)
    finally:
        await engine.dispose()
    return accounts


async def _rooms(manager: httpx.AsyncClient) -> tuple[UUID, ...]:
    room_ids = []
    for _ in range(11):
        result = await checked(
            manager, "POST", "/api/rooms", 201, json={"request_id": str(uuid4())}
        )
        created = result.json()
        if created["projection_status"] != "confirmed":
            raise AssertionError("The cohort room was not confirmed")
        room_ids.append(UUID(created["id"]))
    return tuple(room_ids)


async def _clients(
    stack: AsyncExitStack, urls: tuple[str, str], account: dict[str, str], org: UUID
) -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
    first = await stack.enter_async_context(
        httpx.AsyncClient(base_url=urls[0], timeout=30, trust_env=False)
    )
    await login(first, account, str(org))
    second = await stack.enter_async_context(
        httpx.AsyncClient(
            base_url=urls[1],
            timeout=30,
            trust_env=False,
            cookies=first.cookies,
            headers={"X-CSRF-Token": first.headers["X-CSRF-Token"]},
        )
    )
    me = (await checked(second, "GET", "/api/auth/me", 200)).json()
    if me["id"] != account["id"] or me["is_super_user"] or not me["is_active"]:
        raise AssertionError("The second replica did not recognize the same ordinary member")
    return first, second


async def _reader(
    stack: AsyncExitStack,
    urls: tuple[str, str],
    fixture: WorkFixture,
    account: dict[str, str],
    room_id: UUID,
) -> CohortReader:
    clients = await _clients(stack, urls, account, fixture.org_id)
    created = await checked(
        clients[0], "POST", f"/api/agents/{fixture.agent_a}/conversations", 201, json={}
    )
    conversation = UUID(created.json()["id"])
    visible = await checked(clients[1], "GET", f"/api/conversations/{conversation}", 200)
    if visible.json()["id"] != str(conversation):
        raise AssertionError("The other replica returned a different personal conversation")
    await checked(clients[1], "GET", f"/api/rooms/{room_id}", 200)
    return CohortReader(
        UUID(account["id"]),
        fixture.tenant_id,
        fixture.org_id,
        fixture.agent_a,
        room_id,
        conversation,
        clients,
    )


@asynccontextmanager
async def open_cohort(
    fixture: WorkFixture, *, api_urls: tuple[str, str], reader_count: int = 100
) -> AsyncIterator[TimelineCohort]:
    """Authenticate outside the measurement window. All reader sessions are closed on exit."""
    if api_urls[0] != fixture.api_base or api_urls[0] == api_urls[1]:
        raise ValueError("Two distinct fixture replicas are required")
    for url in api_urls:
        _isolated_admin(url)
        parsed = urlsplit(url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.port is None
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Only the two isolated loopback replica origins are supported")

    if reader_count not in (10, 100):
        raise ValueError("Use ten readers for smoke or one hundred for the acceptance gate")
    accounts = await _accounts(fixture, reader_count)
    outside = await build_fixture(api_urls[0], "other-tenant-control")
    async with AsyncExitStack() as stack:
        managers = await _clients(
            stack, api_urls, fixture.identities.accounts["manager"], fixture.org_id
        )
        manager = managers[0]
        *shards, control_room = await _rooms(manager)
        readers = []
        per_room = reader_count // len(shards)
        for index, account in enumerate(accounts):
            room = shards[index // per_room] if index < reader_count else control_room
            await give(manager, "room", str(room), "user", account["id"], "member")
            if index < reader_count:
                await give(manager, "room", str(fixture.room_id), "user", account["id"], "member")
            await give(manager, "agent", str(fixture.agent_a), "user", account["id"], "consumer")
            reader = await _reader(stack, api_urls, fixture, account, room)
            if index < reader_count:
                await checked(reader.client(0), "GET", f"/api/rooms/{fixture.room_id}", 200)
            readers.append(reader)
        control = readers.pop()
        other = await _reader(
            stack, api_urls, outside, outside.identities.accounts["requester"], outside.room_id
        )
        await checked(other.client(0), "GET", f"/api/rooms/{fixture.room_id}", 404)
        await checked(control.client(1), "GET", f"/api/rooms/{fixture.room_id}", 404)
        await checked(readers[0].client(1), "GET", f"/api/rooms/{shards[1]}", 404)
        await checked(
            readers[-1].client(0), "GET", f"/api/conversations/{readers[0].conversation_id}", 404
        )
        actors = (*readers, control, other)
        if (
            len({actor.user_id for actor in actors}) != reader_count + 2
            or len({actor.conversation_id for actor in actors}) != reader_count + 2
            or other.tenant_id == control.tenant_id
        ):
            raise AssertionError(
                "The cohort needs distinct users, conversations and a second tenant"
            )
        yield TimelineCohort(
            fixture.room_id,
            tuple(shards),
            fixture.agent_a,
            tuple(readers),
            control,
            other,
            managers,
        )
