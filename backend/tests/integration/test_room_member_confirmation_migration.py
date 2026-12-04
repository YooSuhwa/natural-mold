"""Verify the i71 membership confirmation backfill against populated, RLS-forced i70 tables."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from alembic import command
from app.config import settings
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor  # noqa: PLC2701

BEFORE = "i70_rooms"
TARGET = "i71_room_member_confirmation"
INDEX = "ix_rooms_membership_check"
DUE_ROOMS = sa.text("SELECT id FROM rooms WHERE membership_check_at <= CURRENT_TIMESTAMP")


def _seed_i70(db: Connection, tenant: UUID) -> set[UUID]:
    _, org, user, _ = _actor(db, tenant)
    joined = datetime(2026, 3, 12, 5, 6, 7, 123456, UTC)
    ended = joined + timedelta(days=1)
    archived_at = ended + timedelta(days=2)
    active, archived, deleted = uuid4(), uuid4(), uuid4()
    for room, archive_time, delete_time in (
        (active, None, None),
        (archived, archived_at, None),
        (deleted, archived_at, archived_at + timedelta(days=1)),
    ):
        scope = {"room": room, "org": org, "tenant": tenant, "user": user}
        db.execute(
            sa.text(
                "INSERT INTO rooms (id, org_id, tenant_id, user_id, archived_at, deleted_at) "
                "VALUES (:room, :org, :tenant, :user, :archive_time, :delete_time)"
            ),
            {**scope, "archive_time": archive_time, "delete_time": delete_time},
        )
        # The same human had a past interval and then rejoined the room.
        db.execute(
            sa.text(
                "INSERT INTO room_member_periods "
                "(id, room_id, org_id, tenant_id, user_id, joined_at, ended_at, valid_until) "
                "VALUES (:id, :room, :org, :tenant, :user, :join, :end, :until)"
            ),
            [
                {**scope, "id": uuid4(), "join": joined, "end": ended, "until": ended},
                {
                    **scope,
                    "id": uuid4(),
                    "join": ended + timedelta(hours=1),
                    "end": delete_time,
                    "until": None,
                },
            ],
        )
    return {active, archived}


def _intervals(db: Connection) -> list[str]:
    # Compare the complete original rows, including timestamps at database precision.
    return list(
        db.scalars(
            sa.text(
                "SELECT (to_jsonb(p) - 'confirmed_sources')::text "
                "FROM room_member_periods p ORDER BY id"
            )
        )
    )


def _check_upgraded(db: Connection, live: set[UUID], history: list[str]) -> None:
    assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
    assert (
        set(db.scalars(sa.text("SELECT id FROM rooms WHERE membership_check_at IS NOT NULL")))
        == live
    )
    assert set(db.scalars(DUE_ROOMS)) == live
    assert (
        db.scalar(
            sa.text("SELECT count(*) FROM room_member_periods WHERE confirmed_sources IS NOT NULL")
        )
        == 0
    )
    assert _intervals(db) == history
    index = next(index for index in sa.inspect(db).get_indexes("rooms") if index["name"] == INDEX)
    assert index["column_names"] == ["membership_check_at", "id"]
    predicate = index.get("dialect_options", {}).get("postgresql_where")
    assert isinstance(predicate, str) and predicate.strip("()") == "membership_check_at IS NOT NULL"


def _check_application_scope(lab: RlsLab, company_rooms: dict[UUID, set[UUID]]) -> None:
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT current_user = :role AND NOT rolsuper AND NOT rolbypassrls "
                    "FROM pg_roles WHERE rolname=current_user"
                ),
                {"role": lab.role},
            )
            enforced = db.scalars(
                sa.text(
                    "SELECT relname FROM pg_class WHERE oid IN "
                    "('rooms'::regclass, 'room_member_periods'::regclass) AND relrowsecurity "
                    "AND relforcerowsecurity AND NOT pg_has_role(relowner, 'MEMBER')"
                )
            )
            assert set(enforced) == {"rooms", "room_member_periods"}
            assert db.scalar(sa.text("SELECT count(*) FROM rooms")) == 0
        for tenant, visible in company_rooms.items():
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(tenant)}
                )
                assert set(db.scalars(DUE_ROOMS)) == visible
                assert db.scalar(sa.text("SELECT count(*) FROM room_member_periods")) == 6
                tenants = db.scalars(sa.text("SELECT DISTINCT tenant_id FROM room_member_periods"))
                assert set(tenants) == {tenant}
    finally:
        app.dispose()


def test_i71_schedules_every_live_room_without_rewriting_membership_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab() as lab:
        cfg = alembic_config(lab.admin_url)
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        command.downgrade(cfg, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(
                sa.text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")
            )
            rooms = {tenant: _seed_i70(db, tenant) for tenant in (lab.tenant_a, lab.tenant_b)}
            live = set.union(*rooms.values())
            history = _intervals(db)
            assert len(history) == 12
        command.upgrade(cfg, TARGET)
        with lab.admin.connect() as db:
            _check_upgraded(db, live, history)
        _check_application_scope(lab, rooms)
        with lab.admin.begin() as db:
            room = next(iter(live))
            db.execute(
                sa.text("UPDATE rooms SET membership_check_at = NULL WHERE id = :id"), {"id": room}
            )
            db.execute(
                sa.text(
                    "UPDATE room_member_periods "
                    "SET confirmed_sources = json_build_object('owner', NULL) "
                    "WHERE room_id = :id AND ended_at IS NULL"
                ),
                {"id": room},
            )
        command.downgrade(cfg, BEFORE)
        with lab.admin.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == BEFORE
            inspector = sa.inspect(db)
            assert "membership_check_at" not in {
                col["name"] for col in inspector.get_columns("rooms")
            }
            assert "confirmed_sources" not in {
                col["name"] for col in inspector.get_columns("room_member_periods")
            }
            assert INDEX not in {index["name"] for index in inspector.get_indexes("rooms")}
            assert _intervals(db) == history
        command.upgrade(cfg, TARGET)
        with lab.admin.connect() as db:
            _check_upgraded(db, live, history)
