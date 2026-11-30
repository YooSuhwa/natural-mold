"""F-09 routes: shared operating memo + proposals, and editors on memory settings (11.8, 9.7).

``GET memo`` and ``POST memo/proposals`` need ``agent#can_run``; ``PUT memo``, listing
and deciding proposals and the memory settings need ``agent#can_edit`` — a non-owner
editor now works on the agent's own rows (the D-01 owner-only deviation is closed).
"""

import asyncio
from collections.abc import Iterable, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.agent_runtime import runtime_config
from app.authz import runtime
from app.authz.runtime import get_authz, legacy_service
from app.authz.service import AuthzService
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.services import agent_memo_files, agent_memo_service
from tests.authz.authz_service_testkit import RecordingClient
from tests.authz.e01_support import audit_event, seed
from tests.authz.f05_support import CALLER, shared_agent
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession

ME = f"user:{CALLER}"


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime_config, "_DATA_DIR", tmp_path)


@pytest.fixture
def install(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator:
    def _install(service: AuthzService) -> None:
        test_app.dependency_overrides[get_authz] = lambda: service
        monkeypatch.setattr(runtime, "_current", service)

    yield _install
    test_app.dependency_overrides.pop(get_authz, None)


def _enforce(agent_id: UUID, *perms: str, unavailable: bool = False) -> AuthzService:
    allowed: Iterable = {(ME, perm, f"agent:{agent_id}") for perm in perms}
    client = RecordingClient(allowed=frozenset(allowed), unavailable=unavailable)
    return AuthzService(client, mode="enforce")  # type: ignore[arg-type]


async def _agent() -> UUID:
    async with TestSession() as db:
        await seed(db)
        return (await shared_agent(db)).id  # owned by the other org member


def _code(response) -> str:
    return response.json()["error"]["code"]


async def test_host_memo_lock_serializes_writers_without_blocking_the_event_loop() -> None:
    agent_id = uuid4()
    first_at_commit = asyncio.Event()
    release = asyncio.Event()

    async def first_commit() -> None:
        first_at_commit.set()
        await release.wait()

    async def second_commit() -> None:
        pass

    first = asyncio.create_task(
        agent_memo_files.commit_then_write(agent_id, lambda prior: prior + "one", first_commit)
    )
    await asyncio.wait_for(first_at_commit.wait(), timeout=5)
    second = asyncio.create_task(
        agent_memo_files.commit_then_write(agent_id, lambda prior: prior + "two", second_commit)
    )
    try:
        await asyncio.sleep(0)
        assert not second.done()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=5)
    assert agent_memo_files.read_memo(agent_id) == "onetwo"


async def test_memo_committed_during_cancellation_is_still_published() -> None:
    agent_id = uuid4()
    at_commit = asyncio.Event()
    release = asyncio.Event()

    async def commit() -> None:
        at_commit.set()
        await release.wait()

    write = asyncio.create_task(
        agent_memo_files.commit_then_write(agent_id, lambda _: "committed", commit)
    )
    await asyncio.wait_for(at_commit.wait(), timeout=5)
    write.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(write, timeout=5)
    assert agent_memo_files.read_memo(agent_id) == "committed"


async def test_runners_read_and_propose_editors_write_and_decide(
    client: AsyncClient, install
) -> None:
    agent_id = await _agent()
    url = f"/api/agents/{agent_id}/memo"
    agent_memo_service.memo_path(agent_id).parent.mkdir(parents=True)
    agent_memo_service.memo_path(agent_id).write_text("# Team\n")
    install(_enforce(agent_id, "can_run"))
    current = (await client.get(url)).json()
    original_revision = current.pop("revision")
    assert len(original_revision) == 64
    assert current == {"agent_id": str(agent_id), "content": "# Team\n", "enabled": False}
    denied = await client.put(url, json={"enabled": True})
    assert denied.status_code == 403 and _code(denied) == "permission_required"
    listed = await client.get(f"{url}/proposals")
    assert listed.status_code == 403
    off = await client.post(f"{url}/proposals", json={"content": "Ship on Fridays"})
    assert off.status_code == 409 and _code(off) == "AGENT_MEMO_DISABLED"
    install(_enforce(agent_id, "can_run", "can_edit"))
    switched = await client.put(url, json={"enabled": True})
    assert switched.json() == {**current, "enabled": True, "revision": original_revision}
    install(_enforce(agent_id, "can_run"))
    proposed = await client.post(f"{url}/proposals", json={"content": "Ship on Fridays"})
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["visible_to"] == "agent_editors"
    proposal_id = proposed.json()["id"]
    decision = f"{url}/proposals/{proposal_id}/decision"
    assert (await client.post(decision, json={"decision": "approve"})).status_code == 403
    assert agent_memo_service.read_memo(agent_id) == "# Team\n"

    install(_enforce(agent_id, "can_run", "can_edit"))
    assert [row["id"] for row in (await client.get(f"{url}/proposals")).json()] == [proposal_id]
    approved = await client.post(decision, json={"decision": "approve", "content": "Ship Fri"})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert agent_memo_service.read_memo(agent_id) == "# Team\n- Ship Fri\n"
    stale = await client.put(url, json={"content": "", "expected_revision": original_revision})
    assert stale.status_code == 409 and _code(stale) == "AGENT_MEMO_CHANGED"
    assert agent_memo_service.read_memo(agent_id) == "# Team\n- Ship Fri\n"
    again = await client.post(decision, json={"decision": "reject"})
    assert again.status_code == 404 and _code(again) == "MEMORY_PROPOSAL_NOT_FOUND"
    written = await client.put(url, json={"content": "# Rewritten\n"})
    assert written.status_code == 200 and agent_memo_service.read_memo(agent_id) == "# Rewritten\n"
    cleared = await client.put(
        url, json={"content": "", "expected_revision": written.json()["revision"]}
    )
    assert cleared.status_code == 200 and cleared.json()["content"] == ""
    assert not agent_memo_service.memo_path(agent_id).exists()
    async with TestSession() as db:
        updates = (
            await db.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.target_id == str(agent_id), AuditEvent.action == "agent_memo.update"
                )
                .order_by(AuditEvent.created_at)
            )
        ).all()
    assert [u.event_metadata for u in updates] == [
        {"length": None, "enabled": True},
        {"length": len("# Rewritten\n"), "enabled": None},
        {"length": 0, "enabled": None},
    ]
    assert {u.actor_user_id for u in updates} == {CALLER} != {updates[0].owner_user_id}
    decide = await audit_event(agent_id, "agent_memo.proposal_decide")
    assert decide.event_metadata == {"proposal_id": proposal_id, "decision": "approved"}


async def test_company_can_stop_new_memo_proposals(client: AsyncClient, install) -> None:
    agent_id = await _agent()
    url = f"/api/agents/{agent_id}/memo"
    install(_enforce(agent_id, "can_run", "can_edit"))
    assert (await client.put(url, json={"enabled": True})).status_code == 200
    async with TestSession() as db:
        tenant = await db.get(Tenant, TEST_TENANT_ID)
        assert tenant is not None
        tenant.settings = {**tenant.settings, "memory": {"shared_memo_proposals": False}}
        await db.commit()

    denied = await client.post(f"{url}/proposals", json={"content": "Add a team note"})
    assert denied.status_code == 409 and _code(denied) == "AGENT_MEMO_PROPOSALS_DISABLED"
    assert (await client.get(f"{url}/proposals")).json() == []


async def test_memo_routes_are_owner_only_in_legacy_and_fail_closed(
    client: AsyncClient, install
) -> None:
    agent_id = await _agent()
    url = f"/api/agents/{agent_id}/memo"
    install(legacy_service())
    assert (await client.get(url)).status_code == 404
    assert (await client.post(f"{url}/proposals", json={"content": "x"})).status_code == 404
    install(_enforce(agent_id))
    assert _code(await client.get(url)) == "AGENT_NOT_FOUND"
    install(_enforce(agent_id, unavailable=True))
    down = await client.get(url)
    assert down.status_code == 503 and _code(down) == "authz_unavailable"


async def test_a_non_owner_editor_manages_the_agents_memory_settings(
    client: AsyncClient, install
) -> None:
    agent_id = await _agent()
    url = f"/api/agents/{agent_id}/memory-settings"
    install(_enforce(agent_id, "can_run"))
    assert (await client.get(url)).status_code == 403
    install(_enforce(agent_id, "can_run", "can_edit"))
    patched = await client.patch(url, json={"memory_policy_override": "off"})
    assert patched.status_code == 200, patched.text
    assert (await client.get(url)).json()["memory_policy_override"] == "off"
    audited = await audit_event(agent_id, "agent.memory_settings_update")
    assert (audited.actor_user_id, audited.event_metadata) == (
        CALLER,
        {"changed_fields": ["memory_policy_override"]},
    )
    assert audited.owner_user_id != CALLER
    install(legacy_service())
    assert (await client.get(url)).status_code == 404  # legacy: still the owner's only
