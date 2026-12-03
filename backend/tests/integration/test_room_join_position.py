"""Historical periods and older clients acquire the same scoped read baseline."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from alembic import command
from app.config import settings
from app.models.room import Room, RoomMemberPeriod
from app.models.room_journal import RoomEvent
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor  # noqa: PLC2701


def test_upgrade_preserves_membership_and_old_insert_starts_at_locked_room_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous, revision = "i81_room_progress", "i82_room_join_position"
    when = datetime(2026, 1, 2, tzinfo=UTC)
    with rls_lab(revision=previous) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        cfg = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            _, org_id, user_id, _ = _actor(db, lab.tenant_a)
            room = uuid4()
            scope = {"tenant_id": lab.tenant_a, "org_id": org_id, "room_id": room}
            db.execute(
                sa.insert(Room).values(
                    id=room, org_id=org_id, tenant_id=lab.tenant_a, user_id=user_id, journal_seq=2
                )
            )
            for n in (1, 2):
                db.execute(
                    sa.insert(RoomEvent).values(
                        **scope,
                        seq=n,
                        created_at=when + timedelta(minutes=n - 1),
                        origin_id=uuid4(),
                        origin_kind="command",
                        kind="message.posted",
                        audience="room",
                        ordinal=0,
                        frame=0,
                        object_version=1,
                        policy_version="test",
                    )
                )
            period = uuid4()
            db.execute(
                sa.insert(RoomMemberPeriod).values(
                    **scope,
                    id=period,
                    user_id=user_id,
                    joined_at=when,
                    ended_at=when + timedelta(seconds=5),
                )
            )
        command.upgrade(cfg, revision)
        with lab.admin.begin() as db:
            assert (
                db.scalar(
                    sa.select(RoomMemberPeriod.joined_seq).where(RoomMemberPeriod.id == period)
                )
                == 1
            )
        engine = sa.create_engine(lab.app_url)
        try:
            with engine.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :id, true)"),
                    {"id": str(lab.tenant_a)},
                )
                # Omit the new column exactly like an older application.
                assert (
                    db.scalar(
                        sa.insert(RoomMemberPeriod)
                        .values(**scope, user_id=user_id)
                        .returning(RoomMemberPeriod.joined_seq)
                    )
                    == 2
                )
        finally:
            engine.dispose()
        command.downgrade(cfg, previous)
        command.upgrade(cfg, revision)
        with lab.admin.connect() as db:
            assert db.execute(
                sa.select(RoomMemberPeriod.joined_seq).order_by(RoomMemberPeriod.joined_at)
            ).scalars().all() == [1, 2]
