"""C-07 CLI: argument parsing, dry-run default, JSON output and exit codes."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import reconcile
from app.authz.cli import Arguments, parse, run, sync
from app.authz.config import AuthzSettings
from app.authz.reconcile import reconcile_store
from app.config import settings
from app.database import SCOPE_INFO_KEY
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.authz import ResourceGrant
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.reconcile_testkit import seed_fixture
from tests.authz.revocation_testkit import _fresh_pending_hint  # noqa: F401 - autouse
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.member_period_fixture import Projection


def test_parse_defaults_to_dry_run_and_reads_scope_flags():
    tenant = "00000000-0000-0000-0000-000000000001"
    args = parse(["reconcile", "--tenant", tenant, "--json"])
    assert (args.command, args.apply, args.as_json, str(args.tenant), args.org) == (
        "reconcile",
        False,
        True,
        tenant,
        None,
    )
    assert parse(["rebuild", "--apply"]).apply is True
    assert parse(["rebuild", "--dry-run"]).apply is False


@pytest.mark.parametrize(
    "argv",
    [
        ["reconcile", "--apply", "--dry-run"],
        ["rebuild", "--tenant", "00000000-0000-0000-0000-000000000001", "--org", "x"],
        ["reconcile", "--tenant", "not-a-uuid"],
        ["outbox"],
    ],
)
def test_parse_rejects_conflicting_or_invalid_flags(argv: list[str]):
    with pytest.raises(SystemExit) as raised:
        parse(argv)
    assert raised.value.code == 2


@pytest.mark.parametrize("command", ["rebuild", "reconcile"])
async def test_sync_commands_require_a_pinned_model(monkeypatch: pytest.MonkeyPatch, command):
    monkeypatch.setattr(settings, "openfga_store_id", "")
    with pytest.raises(ValueError, match="OPENFGA_STORE_ID"):
        await run(Arguments.model_validate({"command": command}))


async def test_exit_codes_follow_the_remaining_difference(
    db: AsyncSession, capsys: pytest.CaptureFixture[str]
):
    fx = await seed_fixture(db)
    sessions = reconcile.reconcile_sessions(TestSession)
    dry = Arguments(command="reconcile", as_json=True)
    assert await sync(dry, fx.store, sessions) == 1  # bootstrap not run yet: missing tuples
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "dry_run" and report["missing"] > 0 and report["queued"] == 0
    assert await sync(Arguments(command="reconcile", apply=True), fx.store, sessions) == 0
    assert "mode=repair" in capsys.readouterr().out
    assert (await reconcile_store(sessions, fx.store, now=fx.clock.now)).diff == 0
    assert await sync(Arguments(command="rebuild"), fx.store, sessions) == 0
    assert "missing=0 extra=0 changed=0" in capsys.readouterr().out


async def test_rebuild_apply_repairs_through_the_outbox(db: AsyncSession, capsys):
    fx = await seed_fixture(db)
    sessions = reconcile.reconcile_sessions(TestSession)
    args = Arguments(command="rebuild", apply=True, tenant=fx.world.tenant, as_json=True)
    assert await sync(args, fx.store, sessions) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "repair" and report["failed"] == 0
    assert len(report["outbox_ids"]) == report["queued"] > 0  # writes go through the outbox


async def test_failed_outbox_drain_exits_nonzero(db: AsyncSession, capsys):
    fx = await seed_fixture(db)
    sessions = reconcile.reconcile_sessions(TestSession)
    fx.store.failing_objects.add(f"tenant:{fx.world.tenant}")
    assert await sync(Arguments(command="reconcile", apply=True), fx.store, sessions) == 1


async def test_cli_repair_confirms_room_periods_on_its_pinned_store(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_scope(db)
    company = await db.get(Tenant, TEST_TENANT_ID)
    assert company is not None
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
    room = Room(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID)
    db.add(room)
    await db.flush()
    db.add(
        ResourceGrant(
            org_id=room.org_id,
            tenant_id=room.tenant_id,
            resource_type="room",
            resource_id=room.id,
            principal_type="user",
            principal_id=OTHER_USER_ID,
            relation="member",
        )
    )
    await db.commit()
    member_ids = select(RoomMemberPeriod.user_id).where(RoomMemberPeriod.room_id == room.id)
    obj = f"room:{room.id}"
    owner = f"user:{TEST_USER_ID}"
    store = Projection(visible={owner})
    sessions: list[AsyncSession] = []

    def new_session() -> AsyncSession:
        session = TestSession()
        sessions.append(session)
        return session

    @asynccontextmanager
    async def open_store(config: AuthzSettings) -> AsyncIterator[Projection]:
        assert (config.openfga_store_id, config.openfga_model_id) == ("test-store", "test-model")
        yield store

    monkeypatch.setattr(settings, "authz_mode", "enforce")
    monkeypatch.setattr(settings, "authz_enforce_types", "room,agent")
    monkeypatch.setattr(settings, "openfga_store_id", "test-store")
    monkeypatch.setattr(settings, "openfga_model_id", "test-model")
    monkeypatch.setattr("app.authz.cli.open_client", open_store)
    monkeypatch.setattr("app.database.async_session", new_session)
    assert await run(parse(["reconcile", "--dry-run"])) == 1
    assert not store.tuples and not store.checks and not list(await db.scalars(member_ids))

    assert await run(parse(["reconcile", "--apply"])) == 0
    assert (owner, "owner", obj) in store.tuples
    assert {(q.user, q.object) for q in store.checks} == {
        (owner, obj),
        (f"user:{OTHER_USER_ID}", obj),
    }
    assert list(await db.scalars(member_ids)) == [TEST_USER_ID]
    assert sessions and all(s.info[SCOPE_INFO_KEY] == {"app.scope": "platform"} for s in sessions)
