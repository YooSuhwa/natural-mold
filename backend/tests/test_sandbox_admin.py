"""Personal Docker controls are operator-only and never reassign claimed slots."""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app import sandbox_controls as controls
from app.config import settings
from app.feature_settings import WORKSPACE_IDLE_SECONDS, numeric_limit, stored_values
from app.models.audit_event import AuditEvent
from app.services import goal_sandbox_pool as pool
from app.services.goal_sandbox_leases import SandboxScope
from tests.sqlite_test_engine import TestSession

URL = "/api/system/sandboxes"


async def _publish(update: controls.SandboxUpdate) -> controls.Document:
    async with controls.stage(update) as doc:
        return doc


@pytest.fixture(autouse=True)
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(type(settings), "personal_docker", property(lambda _: True))
    for name in ("skill_sandbox_enabled", "goal_sandbox_enabled", "goal_sandbox_warm_pool_enabled"):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(controls, "CONTROL", tmp_path)
    monkeypatch.setattr(controls, "IDENTITY", tmp_path)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    (tmp_path / "default-limit").write_text("8")


async def test_save_clear_reset_and_audit(client: AsyncClient, db: AsyncSession) -> None:
    view = (await client.get(URL)).json()
    assert view["environments"] is None
    assert view["policy"] == view["defaults"]
    body = {"action": "save", "revision": 0, "policy": {**view["policy"], "idle": 75, "reserve": 2}}
    result = await client.put(URL, json=body)
    assert result.status_code == 200
    assert numeric_limit(WORKSPACE_IDLE_SECONDS, stored_values(None, None)) == 75
    assert (await client.put(URL, json=body)).status_code == 409
    cleared = await client.put(URL, json={"action": "clear", "revision": 1})
    assert cleared.json()["policy"] == body["policy"]
    restored = (await client.put(URL, json={"action": "reset", "revision": 2})).json()
    assert restored["policy"] == view["defaults"]
    assert [row["action"] for row in restored["history"]] == ["reset", "clear", "save"]
    actions = await db.scalars(
        select(AuditEvent.action).where(AuditEvent.target_type == "sandbox_settings")
    )
    assert set(actions) == {f"sandbox_settings.{a}" for a in ("save", "reset", "clear")}


async def test_missing_install_and_explicit_off(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "goal_sandbox_warm_pool_enabled", False)
    view = (await client.get(URL)).json()
    assert not view["policy"]["warm"]
    body = {"action": "save", "revision": 0, "policy": {**view["policy"], "warm": True}}
    assert (await client.put(URL, json=body)).status_code == 422
    (controls.IDENTITY / "default-limit").unlink()
    assert (await client.get(URL)).json() is None
    assert (await client.put(URL, json=body)).status_code == 409
    assert controls.read().revision == 0


async def test_strict_input_and_optimistic_write_guard(client: AsyncClient) -> None:
    defaults = controls.defaults()
    for bad in (
        {"max_count": -1},
        {"reserve": 9},
        {"idle": 999, "retention": 60},
        {"enabled": "yes"},
        {"warm_idle": 0},
        {"unknown": True},
    ):
        payload = {"revision": 0, "action": "save", "policy": {**defaults.model_dump(), **bad}}
        assert (await client.put(URL, json=payload)).status_code == 422
    update = controls.SandboxUpdate(revision=0, action="save", policy=defaults)
    outcomes = await asyncio.gather(*(_publish(update) for _ in range(2)), return_exceptions=True)
    assert sum(isinstance(value, controls.Conflict) for value in outcomes) == 1
    assert controls.read().revision == 1


async def test_usage_does_not_expose_docker_identity_or_stale_data(client: AsyncClient) -> None:
    sample = {
        "id": "secret-provider-id",
        "standby": True,
        "ephemeral": False,
        "paused": False,
        "cpu": 1.2,
        "memory": 456,
        "token": "sensitive",
    }
    path = controls.IDENTITY / "metrics.json"
    path.write_text(json.dumps({"at": time.time(), "rows": [sample]}))
    result = await client.get(URL)
    assert "secret-provider-id" not in result.text and "sensitive" not in result.text
    (item,) = result.json()["environments"]
    assert item["state"] == "standby" and item["cpu"] == 1.2 and item["memory"] == 456
    path.write_text(json.dumps({"at": time.time() - 30, "rows": [sample]}))
    assert (await client.get(URL)).json()["environments"] is None


async def test_clear_preserves_claimed_and_stays_empty_until_next_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = pool.WorkerPool(TestSession)
    monkeypatch.setattr(pool.WarmPool, "allowed", AsyncMock(return_value=True))
    boxes = [SimpleNamespace(id=f"box-{i}", close=AsyncMock()) for i in range(4)]
    monkeypatch.setattr(pool.provider, "create_empty", AsyncMock(side_effect=boxes))
    delete = AsyncMock()
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    policy = controls.defaults().model_copy(update={"reserve": 2})
    await _publish(controls.SandboxUpdate(revision=0, action="save", policy=policy))
    await group.refresh()
    assert len(group.slots) == 2

    scope = SandboxScope(
        tenant_id=uuid4(),
        org_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        agent_id=uuid4(),
        goal_id=None,
        goal_version=None,
        skill_id=uuid4(),
        skill_hash="a" * 64,
        policy_hash="b" * 64,
        policy_version=1,
        image=pool.goal_sandbox_provider_fingerprint(),
    )
    assert group.take(scope)
    await _publish(controls.SandboxUpdate(revision=1, action="clear"))
    assert group.take(scope) is None
    await group.refresh()
    await group.refresh()
    assert not group.slots
    delete.assert_awaited_once()
    assert delete.await_args and delete.await_args.args[1] == "box-1"
    group.record_activity()
    await group.refresh()
    assert len(group.slots) == 2
    await group.discard()


@pytest.mark.parametrize("action", ["save", "reset", "clear"])
async def test_failed_commit_never_exposes_pending_settings(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    view = (await client.get(URL)).json()
    first = {"action": "save", "revision": 0, "policy": {**view["policy"], "reserve": 2}}
    assert (await client.put(URL, json=first)).status_code == 200
    previous = controls.read()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fail_commit(self: AsyncSession) -> None:
        entered.set()
        await release.wait()
        raise OperationalError("test", {}, RuntimeError("audit refused"))

    change = {"action": action, "revision": 1}
    if action == "save":
        change["policy"] = {**first["policy"], "idle": 30, "retention": 60}
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", fail_commit)
        request = asyncio.create_task(client.put(URL, json=change))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            during = controls.read()
        finally:
            release.set()
        result = (await asyncio.gather(request, return_exceptions=True))[0]
    assert during == previous
    assert controls.read() == previous
    assert not isinstance(result, BaseException) and result.status_code == 503
    assert not (controls.CONTROL / "settings.tmp").exists()
    assert (await client.put(URL, json=change)).status_code == 200


async def test_worker_restarts_respect_clear_until_workspace_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refill = AsyncMock()
    monkeypatch.setattr(pool.WarmPool, "refresh", refill)
    await _publish(controls.SandboxUpdate(action="clear", revision=0))
    restarted = pool.WorkerPool(TestSession)
    await restarted.refresh()
    refill.assert_not_awaited()
    assert restarted.suspended
    restarted.record_activity()
    await restarted.refresh()
    refill.assert_awaited_once()
    after_use = pool.WorkerPool(TestSession)
    await after_use.refresh()
    assert refill.await_count == 2
    await _publish(controls.SandboxUpdate(action="clear", revision=1))
    monkeypatch.setattr(pool, "_pool", after_use)
    pool.record_completion()
    await after_use.refresh()
    assert after_use.suspended
    assert isinstance(controls.read().cleared, int)
    await _publish(controls.SandboxUpdate(action="reset", revision=2))
    again = pool.WorkerPool(TestSession)
    await again.refresh()
    assert again.suspended
    assert refill.await_count == 2
