"""Deterministic lease expiry, publication and cleanup recovery cases."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.migrations.org_authz_v1.contracts import ORG, TENANT
from app.models.goal_sandbox import GoalSandbox
from app.services import goal_sandbox_leases as leases
from tests.authz.registration_fixture import seed_registration_default

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=2)
MANIFEST = {"output.bin": "a" * 64}


@pytest.fixture
async def scope(db: AsyncSession) -> leases.SandboxScope:
    await seed_registration_default(db)
    return leases.SandboxScope(
        tenant_id=TENANT,
        org_id=ORG,
        user_id=uuid4(),
        conversation_id=uuid4(),
        goal_id=uuid4(),
        goal_version=1,
        agent_id=uuid4(),
        skill_id=uuid4(),
        policy_version=1,
        policy_hash="1" * 64,
        skill_hash="2" * 64,
        image="sha256:123",
    )


async def _start(db: AsyncSession, scope: leases.SandboxScope) -> leases.SandboxClaim:
    claim = await leases.acquire(db, scope, ttl=STEP, now=START)
    assert claim is not None and claim.action == "create"
    assert await leases.bind_provider(db, claim, "provider-test", now=START)
    return claim


async def _maintenance(
    db: AsyncSession,
    scope: leases.SandboxScope,
    step: int,
    *,
    disabled: bool = False,
) -> leases.SandboxClaim | None:
    now = START + step * STEP
    return await leases.claim_maintenance(
        db,
        scope.tenant_id,
        org_id=scope.org_id,
        ttl=STEP,
        idle_before=now - STEP,
        expire_before=now - 4 * STEP,
        disabled=disabled,
        now=now,
    )


async def test_unknown_writer_never_reenters_sandbox_even_after_it_expires(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    expired = await _start(db, scope)
    assert not await leases.finish(db, expired, manifest={}, now=START)
    assert not await leases.record_outputs_ready(db, expired, manifest={}, now=START + STEP)
    assert await leases.acquire(db, scope, ttl=STEP, now=START + STEP) is None
    recovery = await _maintenance(db, scope, 1)
    assert recovery and recovery.action == "recover" and recovery.pending_manifest is None
    assert not await leases.lock_writer(db, expired, now=START + STEP)
    assert not await leases.complete_maintenance(db, recovery, manifest={}, now=START + STEP)
    assert await leases.mark_unresolved(db, recovery, "unconfirmed_writer", now=START + STEP)
    assert await _maintenance(db, scope, 9) is None
    # D2: the unresolved sandbox is never entered again, but it no longer blocks the
    # conversation; the next call gets a new sandbox.
    fresh = await leases.acquire(db, scope, ttl=STEP, now=START + 9 * STEP)
    assert fresh and fresh.action == "create" and fresh.workspace_id != expired.workspace_id
    row = await db.get(GoalSandbox, expired.workspace_id)
    assert row and row.state == "unresolved" and row.resolution_reason == "unconfirmed_writer"


async def test_crashed_publication_must_recover_exact_staged_hash_before_delete(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    run = uuid4()
    claim = await _start(db, scope)
    assert await leases.record_outputs_ready(db, claim, manifest=MANIFEST, run_id=run, now=START)
    assert await leases.record_outputs_ready(db, claim, manifest=MANIFEST, run_id=run, now=START)
    assert not await leases.record_outputs_ready(db, claim, manifest={}, now=START)
    assert not await leases.finish(db, claim, manifest={}, now=START)
    recovery = await _maintenance(db, scope, 2)
    assert recovery and recovery.action == "recover" and recovery.pending_manifest == MANIFEST
    assert recovery.output_run_id == run
    assert not await leases.complete_maintenance(db, recovery, manifest={}, now=START + 2 * STEP)
    assert await leases.complete_maintenance(db, recovery, manifest=MANIFEST, now=START + 2 * STEP)
    deleting = await _maintenance(db, scope, 2)
    assert deleting and deleting.action == "delete" and deleting.manifest == MANIFEST
    assert deleting.output_run_id == run
    assert await leases.complete_maintenance(db, deleting, now=START + 2 * STEP)
    row = await db.get(GoalSandbox, claim.workspace_id)
    assert row and row.deleted_at is not None and row.receipt == MANIFEST
    fresh = await leases.acquire(db, scope, ttl=STEP, now=START + 2 * STEP)
    assert fresh and fresh.action == "create" and fresh.workspace_id != claim.workspace_id


async def test_pause_resume_keeps_provenance_and_new_attempt_stages_own_receipt(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    first = await _start(db, scope)
    assert await leases.record_outputs_ready(db, first, manifest=MANIFEST, now=START)
    assert await leases.finish(db, first, manifest=MANIFEST, now=START)
    paused = await _maintenance(db, scope, 1)
    assert paused and paused.action == "pause" and paused.provider_id == "provider-test"
    assert await leases.complete_maintenance(db, paused, now=START + STEP)
    resumed = await leases.acquire(db, scope, ttl=STEP, now=START + STEP)
    assert resumed and resumed.action == "resume" and resumed.manifest == MANIFEST
    assert resumed.pending_manifest is None
    assert await leases.abandon(db, resumed, now=START + STEP)
    recovery = await _maintenance(db, scope, 1)
    assert recovery and recovery.pending_manifest is None
    assert not await leases.complete_maintenance(db, recovery, manifest=MANIFEST, now=START + STEP)
    assert await leases.retire_erased_scope(db, recovery, now=START + STEP)
    deletion = await _maintenance(db, scope, 1)
    assert deletion and deletion.action == "delete"


async def test_parallel_readers_delay_disabled_workspace_retirement_and_wrong_scope_cannot_release(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    writer = await _start(db, scope)
    first = await leases.acquire_read(db, scope, ttl=STEP * 3, now=START)
    assert first is not None
    party = {
        "tenant_id": scope.tenant_id,
        "org_id": scope.org_id,
        "user_id": scope.user_id,
        "conversation_id": scope.conversation_id,
    }
    second = await leases.acquire_conversation_reads(db, **party, ttl=STEP, now=START)
    assert len(second) == 1
    assert await leases.record_outputs_ready(db, writer, manifest={}, now=START)
    assert await leases.finish(db, writer, manifest={}, now=START)
    assert not await leases.release_read(db, replace(scope, goal_id=uuid4()), first, now=START)
    assert (
        await leases.release_conversation_reads(
            db, **{**party, "user_id": uuid4()}, tokens=second, now=START
        )
        == 0
    )
    assert (
        await leases.renew_conversation_reads(db, **party, tokens=second, ttl=STEP * 4, now=START)
        == 1
    )
    assert await leases.release_read(db, scope, first, now=START)
    assert await _maintenance(db, scope, 2, disabled=True) is None
    assert (
        await leases.release_conversation_reads(db, **party, tokens=second, now=START + 2 * STEP)
        == 1
    )
    claim = await _maintenance(db, scope, 2, disabled=True)
    assert claim and claim.action == "delete"


async def test_leases_are_clock_bounded_and_scope_is_immutable(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    writer = await _start(db, scope)
    for changed in (
        replace(scope, image="new"),
        replace(scope, policy_version=2),
        replace(scope, skill_hash="c" * 64),
    ):
        assert changed.fingerprint != scope.fingerprint
        wrong_scope = replace(writer, scope=changed)
        assert not await leases.lock_operation(db, wrong_scope, now=START)
    with pytest.raises(ValueError, match="invalid sandbox output"):
        await leases.record_outputs_ready(db, writer, manifest={"../other": "0" * 64}, now=START)
    assert not await leases.bind_provider(db, writer, "different-provider", now=START)
    assert await leases.record_outputs_ready(db, writer, manifest={}, now=START)
    assert await leases.finish(db, writer, manifest={}, now=START)
    claim = await _maintenance(db, scope, 1)
    assert claim and claim.action == "pause"
    assert await leases.fail_maintenance(db, claim, now=START + STEP)
    assert await _maintenance(db, scope, 1) is None
    deleting = await _maintenance(db, scope, 2)
    assert deleting and deleting.action == "delete"


async def test_idle_pause_does_not_extend_last_use_retention(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    writer = await _start(db, scope)
    assert await leases.record_outputs_ready(db, writer, manifest={}, now=START)
    assert await leases.finish(db, writer, manifest={}, now=START)
    pause = await _maintenance(db, scope, 2)
    assert pause and await leases.complete_maintenance(db, pause, now=START + 2 * STEP)
    expired = await _maintenance(db, scope, 4)
    assert expired and expired.action == "delete"


async def test_approved_skills_resume_one_workspace_and_retire_against_all_original_grants(
    db: AsyncSession,
    scope: leases.SandboxScope,
) -> None:
    other_id = uuid4()
    other_hash = "3" * 64
    selected = ((scope.skill_id, scope.skill_hash), (other_id, other_hash))
    first = replace(scope, skill_set=selected)
    second = replace(scope, skill_id=other_id, skill_hash=other_hash, skill_set=selected[::-1])
    assert first.fingerprint == second.fingerprint
    writer = await _start(db, first)
    assert await leases.record_outputs_ready(db, writer, manifest=MANIFEST, now=START)
    assert await leases.finish(db, writer, manifest=MANIFEST, now=START)
    same = await leases.acquire(db, second, ttl=STEP, now=START)
    assert same and same.action == "connect" and same.workspace_id == writer.workspace_id
    assert same.scope.skill_id == other_id and same.manifest == MANIFEST
    row = await db.get(GoalSandbox, same.workspace_id)
    assert row and (row.skill_id, row.skill_hash) == min(selected)
    assert leases.SandboxScope.from_workspace(row).approved_skills == tuple(sorted(selected))
    assert await leases.record_outputs_ready(db, same, manifest=MANIFEST, now=START)
    assert await leases.finish(db, same, manifest=MANIFEST, now=START)
    pause = await _maintenance(db, first, 1)
    assert pause and pause.scope.approved_skills == tuple(sorted(selected))
    assert pause.scope.fingerprint == second.fingerprint


async def test_unapproved_or_changed_skill_cannot_attach_to_workspace(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    other = uuid4()
    shared = replace(scope, skill_set=((scope.skill_id, scope.skill_hash), (other, "3" * 64)))
    claimed = await _start(db, shared)
    for restricted in (
        scope,
        replace(shared, skill_set=((scope.skill_id, scope.skill_hash), (other, "4" * 64))),
    ):
        assert restricted.fingerprint != shared.fingerprint
        assert not await leases.lock_writer(db, replace(claimed, scope=restricted), now=START)
        new = await leases.acquire(db, restricted, ttl=STEP, now=START)
        assert new and new.action == "create" and new.workspace_id != claimed.workspace_id
    assert (
        scope.fingerprint
        == replace(scope, skill_set=((scope.skill_id, scope.skill_hash),)).fingerprint
    )
    with pytest.raises(ValueError, match="approved sandbox skill set"):
        replace(shared, skill_id=uuid4())
    with pytest.raises(ValueError, match="approved sandbox skill set"):
        replace(shared, skill_set=((scope.skill_id, scope.skill_hash), (scope.skill_id, "4" * 64)))


# --- D2: conversation workspaces ---------------------------------------------------------


async def _ready(db: AsyncSession, scope: leases.SandboxScope, at: datetime) -> leases.SandboxClaim:
    claim = await leases.acquire(db, scope, ttl=STEP, now=at)
    assert claim is not None and claim.action == "create"
    assert await leases.bind_provider(db, claim, f"provider-{uuid4()}", now=at)
    assert await leases.record_outputs_ready(db, claim, manifest={}, run_id=uuid4(), now=at)
    assert await leases.finish(db, claim, manifest={}, now=at)
    return claim


def test_a_goal_is_optional_but_whole() -> None:
    base: dict = {
        "tenant_id": TENANT,
        "org_id": ORG,
        "user_id": uuid4(),
        "conversation_id": uuid4(),
        "agent_id": uuid4(),
        "skill_id": uuid4(),
        "policy_version": 1,
        "policy_hash": "1" * 64,
        "skill_hash": "2" * 64,
        "image": "sha256:123",
    }
    conversation = leases.SandboxScope(**base, goal_id=None, goal_version=None)
    legacy = leases.SandboxScope(**base, goal_id=uuid4(), goal_version=1)
    assert conversation.fingerprint != legacy.fingerprint
    for goal_id, goal_version in ((uuid4(), None), (None, 1), (uuid4(), 0)):
        with pytest.raises(ValueError, match="goal|version"):
            leases.SandboxScope(**base, goal_id=goal_id, goal_version=goal_version)


async def test_a_legacy_goal_workspace_keeps_its_stored_fingerprint(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    claim = await _ready(db, scope, START)
    row = await db.get(GoalSandbox, claim.workspace_id)
    assert row is not None and row.goal_id == scope.goal_id
    assert leases.SandboxScope.from_workspace(row).fingerprint == row.scope_hash


@pytest.mark.parametrize(
    "change",
    [
        {"goal_id": None, "goal_version": None},  # the legacy goal workspace → conversation
        {"policy_version": 2, "policy_hash": "3" * 64},
        {"skill_hash": "4" * 64},
        {"image": "sha256:456"},
    ],
)
async def test_a_new_generation_retires_the_old_workspace(
    db: AsyncSession, scope: leases.SandboxScope, change: dict
) -> None:
    old = await _ready(db, scope, START)
    new = await leases.acquire(db, replace(scope, **change), ttl=STEP * 10, now=START + STEP)
    assert new is not None and new.action == "create" and new.workspace_id != old.workspace_id
    row = await db.get(GoalSandbox, old.workspace_id)
    assert row and (row.state, row.resolution_reason) == ("retiring", "superseded")
    deleting = await _maintenance(db, scope, 2)
    assert deleting and deleting.workspace_id == old.workspace_id and deleting.action == "delete"
    assert await leases.complete_maintenance(db, deleting, now=START + 2 * STEP)
    row = await db.get(GoalSandbox, old.workspace_id)
    assert row and row.state == "deleted"


async def test_a_retired_workspace_waits_for_its_reader(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    old = await _ready(db, scope, START)
    token = await leases.acquire_read(db, scope, ttl=STEP * 5, now=START)
    assert token is not None
    newer = replace(scope, policy_version=2, policy_hash="3" * 64)
    assert await leases.acquire(db, newer, ttl=STEP * 10, now=START + STEP)
    assert await _maintenance(db, scope, 2) is None  # the read still holds it
    assert await leases.release_read(db, scope, token, now=START + 2 * STEP)
    deleting = await _maintenance(db, scope, 2)
    assert deleting and deleting.workspace_id == old.workspace_id


async def test_busy_and_other_skill_workspaces_are_left_alone(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    busy = await leases.acquire(db, scope, ttl=STEP * 10, now=START)
    assert busy is not None
    other_skill = await _ready(db, replace(scope, skill_id=uuid4()), START)
    newer = replace(scope, policy_version=2, policy_hash="3" * 64)
    assert await leases.acquire(db, newer, ttl=STEP, now=START + STEP)
    busy_row = await db.get(GoalSandbox, busy.workspace_id)
    other_row = await db.get(GoalSandbox, other_skill.workspace_id)
    assert busy_row and busy_row.state == "executing"
    assert other_row and other_row.state == "ready"


async def test_a_workspace_waiting_for_deletion_does_not_block_the_conversation(
    db: AsyncSession, scope: leases.SandboxScope
) -> None:
    """After a crash recovery the row waits for deletion (``retiring``) under the same
    fingerprint; a conversation-wide scope would otherwise stay blocked until it is gone."""
    run = uuid4()
    claim = await _start(db, scope)
    assert await leases.record_outputs_ready(db, claim, manifest=MANIFEST, run_id=run, now=START)
    recovery = await _maintenance(db, scope, 2)
    assert recovery and recovery.action == "recover"
    assert await leases.complete_maintenance(db, recovery, manifest=MANIFEST, now=START + 2 * STEP)
    row = await db.get(GoalSandbox, claim.workspace_id)
    assert row and row.state == "retiring"
    fresh = await leases.acquire(db, scope, ttl=STEP * 10, now=START + 2 * STEP)
    assert fresh and fresh.action == "create" and fresh.workspace_id != claim.workspace_id
    deleting = await _maintenance(db, scope, 3)
    assert deleting and deleting.workspace_id == claim.workspace_id
    assert deleting.action == "delete"
    assert await leases.complete_maintenance(db, deleting, now=START + 3 * STEP)
