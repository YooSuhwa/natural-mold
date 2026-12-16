"""An unused personal workspace can be handed off once and only while eligible."""

import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent_runtime import goal_sandbox_provider as provider
from app.agent_runtime.skill_sandbox import SkillSandboxError
from app.config import settings
from app.services import goal_sandbox_pool as pool
from app.services.goal_sandbox_leases import SandboxScope
from tests.sqlite_test_engine import TestSession


@pytest.fixture
def scope(monkeypatch: pytest.MonkeyPatch) -> SandboxScope:
    monkeypatch.setattr(type(settings), "personal_docker", property(lambda _: True))
    monkeypatch.setattr(settings, "goal_sandbox_warm_pool_enabled", True)
    monkeypatch.setattr(settings, "skill_sandbox_image", "sha256:" + "a" * 64)
    return SandboxScope(
        tenant_id=uuid4(),
        org_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        agent_id=uuid4(),
        skill_id=uuid4(),
        goal_id=None,
        goal_version=None,
        policy_hash="1" * 64,
        skill_hash="2" * 64,
        policy_version=1,
        image=pool.goal_sandbox_provider_fingerprint(),
    )


async def test_only_one_take_and_never_clean_up_an_owned_slot(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    box = SimpleNamespace(id="blank", close=AsyncMock())
    create = AsyncMock(return_value=box)
    delete = AsyncMock()
    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(provider, "create_empty", create)
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    await worker.refresh()
    await worker.refresh()
    create.assert_awaited_once()
    box.close.assert_awaited_once()
    assert create.await_args is not None
    wid = create.await_args.args[0]
    assert worker.take(scope) == (wid, "blank")
    assert worker.wake.is_set() and worker.take(scope) is None
    await worker.discard()
    delete.assert_not_awaited()


@pytest.mark.parametrize("reason", ["off", "expired", "profile", "company"])
async def test_disallowed_or_expired_misses(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    worker = pool.WarmPool(TestSession)
    if reason == "off":
        monkeypatch.setattr(settings, "goal_sandbox_warm_pool_enabled", False)
    if reason == "company":
        monkeypatch.setattr(type(settings), "personal_docker", property(lambda _: False))
    wid = uuid4()
    worker.slot = pool.Standby(
        wid,
        "blank",
        scope.image if reason != "profile" else "old",
        time.monotonic() + (-1 if reason == "expired" else 90),
    )
    assert worker.take(scope) is None
    delete = AsyncMock()
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=False))
    await worker.refresh()
    delete.assert_awaited_once_with(wid, "blank")
    assert worker.slot is None


async def test_revoke_during_preparation(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    box = SimpleNamespace(id="blank", close=AsyncMock())
    create = AsyncMock(return_value=box)
    delete = AsyncMock()
    monkeypatch.setattr(worker, "allowed", AsyncMock(side_effect=[True, False]))
    monkeypatch.setattr(provider, "create_empty", create)
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    await worker.refresh()
    assert worker.take(scope) is None
    assert create.await_args is not None
    delete.assert_awaited_once_with(create.await_args.args[0], "blank")
    box.close.assert_awaited_once()


async def test_renewal_cannot_race_with_handoff(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    wid = uuid4()
    worker.slot = pool.Standby(wid, "blank", scope.image, time.monotonic() + 10)
    started, release = asyncio.Event(), asyncio.Event()

    async def renew(*args: object) -> bool:
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(pool.cleanup, "renew_standby", renew)
    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=True))
    task = asyncio.create_task(worker.refresh())
    await asyncio.wait_for(started.wait(), 2)
    assert worker.take(scope) is None
    release.set()
    await task
    assert worker.take(scope) == (wid, "blank")


@pytest.mark.parametrize("bad", ["workspace", "image", "id", "allow", "rules", "none"])
async def test_warm_connect_verifies_identity_and_egress(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    wid = uuid4()
    create = AsyncMock()
    monkeypatch.setattr(provider.Sandbox, "create", create)
    await provider.create_empty(wid, timedelta(seconds=180), standby=True)
    assert create.await_args is not None
    metadata = create.await_args.kwargs["metadata"]
    assert all(len(value) <= 63 for value in metadata.values())
    assert metadata["image_sha256_a"] + metadata["image_sha256_b"] == "a" * 64
    if bad == "workspace":
        metadata["workspace_id"] = str(uuid4())
    if bad == "image":
        metadata["image_sha256_b"] = "b" * 32
    manager = AsyncMock()
    manager.__aenter__.return_value = manager
    manager.get_sandbox_info.return_value = SimpleNamespace(
        id="other" if bad == "id" else "box", metadata=metadata
    )
    monkeypatch.setattr(provider.SandboxManager, "create", AsyncMock(return_value=manager))
    box = AsyncMock()
    box.id = "box"
    box.get_egress_policy.return_value = SimpleNamespace(
        default_action="allow" if bad == "allow" else "deny", egress=[1] if bad == "rules" else []
    )
    connect = AsyncMock(return_value=box)
    monkeypatch.setattr(provider.Sandbox, "connect", connect)

    async def open_box() -> object:
        return await provider.open_workspace(
            workspace_id=wid, action="warm", provider_id="box", timeout_seconds=30
        )

    if bad == "none":
        assert await open_box() is box
        box.renew.assert_awaited_once()
    else:
        with pytest.raises(SkillSandboxError):
            await open_box()
        box.renew.assert_not_awaited()
        if bad in {"workspace", "image", "id"}:
            connect.assert_not_awaited()
        else:
            box.close.assert_awaited_once()


async def test_idle_worker_drains_only_unclaimed_slot_and_wakes_on_use(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    allowed = AsyncMock(return_value=True)
    delete = AsyncMock()
    box = SimpleNamespace(id="replacement", close=AsyncMock())
    create = AsyncMock(return_value=box)
    monkeypatch.setattr(worker, "allowed", allowed)
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    monkeypatch.setattr(provider, "create_empty", create)
    monkeypatch.setattr(pool, "_pool", worker)
    wid = uuid4()
    worker.slot = pool.Standby(wid, "old", scope.image, time.monotonic() + 90)
    worker.last_activity -= settings.goal_sandbox_warm_pool_idle_seconds
    assert worker.take(scope) is None
    await worker.refresh()
    await worker.refresh()
    delete.assert_awaited_once_with(wid, "old")
    allowed.assert_not_awaited()
    create.assert_not_awaited()
    pool.record_activity()
    assert worker.wake.is_set()
    await worker.refresh()
    assert create.await_args is not None
    assert worker.take(scope) == (create.await_args.args[0], "replacement")
    worker.last_activity -= settings.goal_sandbox_warm_pool_idle_seconds
    await worker.refresh()
    delete.assert_awaited_once_with(wid, "old")


async def test_activity_before_idle_tick_does_not_revive_stale_slot(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    worker.slot = pool.Standby(uuid4(), "old", scope.image, time.monotonic() + 90)
    worker.last_activity -= settings.goal_sandbox_warm_pool_idle_seconds
    worker.record_activity()
    assert worker.take(scope) is None
    delete = AsyncMock()
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=False))
    await worker.refresh()
    delete.assert_awaited_once()


async def test_idle_during_provision_never_publishes_slot(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = pool.WarmPool(TestSession)
    delete = AsyncMock()
    box = SimpleNamespace(id="blank", close=AsyncMock())

    async def delayed(*args: object, **kwargs: object) -> SimpleNamespace:
        worker.last_activity -= settings.goal_sandbox_warm_pool_idle_seconds
        return box

    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(pool.cleanup, "delete", delete)
    monkeypatch.setattr(provider, "create_empty", delayed)
    await worker.refresh()
    assert worker.slot is None
    delete.assert_awaited_once()
    box.close.assert_awaited_once()


async def test_full_pool_defers_refill(
    scope: SandboxScope, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opensandbox.exceptions import SandboxApiException, SandboxError

    worker = pool.WarmPool(TestSession)
    denied = SandboxApiException(status_code=429, error=SandboxError("MOLDY_CAPACITY"))
    create = AsyncMock(side_effect=denied)
    monkeypatch.setattr(worker, "allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(provider, "create_empty", create)
    await worker.refresh()
    await worker.refresh()
    create.assert_awaited_once()
    assert worker.take(scope) is None
    worker.retry_after = 0
    await worker.refresh()
    assert create.await_count == 2
