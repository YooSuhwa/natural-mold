"""Verify the i74 file archive under non-owner PostgreSQL row-level security."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError

from alembic import command
from app.config import settings
from app.models.room import RoomFileVersion
from app.models.room_file import RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.test_room_schema_migration import (  # noqa: PLC2701
    Actor,
    _insert_rows,
    _reject,
    _seed_actor,
    _tables,
)

BEFORE = "i73_room_journal"
TARGET = "i74_room_files"
FILE_TABLES = {
    "room_file_objects",
    "room_file_candidates",
    "room_file_publications",
    "room_message_files",
    "room_message_file_outputs",
}


def _publication(db: Connection, actor: Actor, graph: dict[str, UUID]) -> dict[str, UUID]:
    scope = {
        "room_id": graph["rooms"],
        "org_id": actor.context.org_id,
        "tenant_id": actor.context.tenant_id,
    }
    artifact = {
        **scope,
        "id": graph["room_file_versions"],
        "object_id": uuid4(),
        "receipt_id": uuid4(),
    }
    db.execute(
        sa.insert(RoomFileObject).values(
            id=artifact["object_id"], cleanup_after=datetime.now(UTC), **scope
        )
    )
    db.execute(
        sa.insert(RoomCommandReceipt).values(
            id=artifact["receipt_id"],
            actor_user_id=actor.context.user_id,
            member_period_id=graph["room_member_periods"],
            command_id=uuid4(),
            operation="file_upload",
            request_digest="a" * 64,
            digest_version="tenant-hmac-v1:01234567",
            **scope,
        )
    )
    db.execute(
        sa.insert(RoomFilePublication).values(
            **artifact,
            approved_by=actor.context.user_id,
            sha256="a" * 64,
            policy_version="v1",
            detector_version="v1",
            policy_semantics="b" * 64,
        )
    )
    return artifact


def _check_non_owner(lab: RlsLab, files: list[dict[str, UUID]]) -> None:
    engine = sa.create_engine(lab.app_url)
    try:
        with engine.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT current_user=:role AND NOT rolsuper AND NOT rolbypassrls "
                    "FROM pg_roles WHERE rolname=current_user"
                ),
                {"role": lab.role},
            )
            guarded = db.execute(
                sa.text(
                    "SELECT relname FROM pg_class WHERE relname=ANY(:tables) "
                    "AND relnamespace='public'::regnamespace "
                    "AND relrowsecurity AND relforcerowsecurity "
                    "AND NOT pg_has_role(relowner,'MEMBER') "
                    "AND has_table_privilege(oid,'SELECT') AND has_table_privilege(oid,'INSERT') "
                    "AND has_table_privilege(oid,'UPDATE') AND has_table_privilege(oid,'DELETE')"
                ),
                {"tables": sorted(FILE_TABLES)},
            )
            assert set(guarded.scalars()) == FILE_TABLES
            assert db.scalars(sa.select(RoomFilePublication.id)).all() == []
        for tenant in (lab.tenant_a, lab.tenant_b):
            with engine.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id',:t,true)"), {"t": str(tenant)}
                )
                own = [item for item in files if item["tenant_id"] == tenant]
                other = next(item for item in files if item["tenant_id"] != tenant)
                assert set(db.scalars(sa.select(RoomFilePublication.id))) == {
                    item["id"] for item in own
                }
                assert set(db.scalars(sa.select(RoomFileObject.id))) == {
                    item["object_id"] for item in own
                }
                assert (
                    db.execute(
                        sa.delete(RoomFilePublication).where(RoomFilePublication.id == other["id"])
                    ).rowcount
                    == 0
                )
                with pytest.raises(ProgrammingError) as foreign, db.begin_nested():
                    db.execute(
                        sa.insert(RoomFileObject).values(
                            id=uuid4(),
                            org_id=other["org_id"],
                            tenant_id=other["tenant_id"],
                            room_id=other["room_id"],
                            cleanup_after=datetime.now(UTC),
                        )
                    )
                assert getattr(foreign.value.orig, "sqlstate", None) == "42501"
    finally:
        engine.dispose()


def test_file_publications_remain_within_room_and_company(monkeypatch: pytest.MonkeyPatch) -> None:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        actors = [_seed_actor(lab, t) for t in (lab.tenant_a, lab.tenant_a, lab.tenant_b)]
        with lab.admin.begin() as db:
            base = _tables(db)
            graphs = [_insert_rows(db, base, actor) for actor in actors]
        for rev in (TARGET, BEFORE, TARGET):
            if rev == BEFORE:
                command.downgrade(config, rev)
            else:
                command.upgrade(config, rev)
            with lab.admin.connect() as db:
                assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == rev
                assert set(db.scalars(sa.select(RoomFileVersion.id))) == {
                    graph["room_file_versions"] for graph in graphs
                }
                assert set(sa.inspect(db).get_table_names()) & FILE_TABLES == (
                    FILE_TABLES if rev == TARGET else set()
                )
        with lab.admin.begin() as db:
            assert db.scalar(sa.select(sa.func.count()).select_from(RoomFilePublication)) == 0
            files = [
                _publication(db, actor, graph) for actor, graph in zip(actors, graphs, strict=True)
            ]
            first = files[0]
            for other in files[1:]:
                # The source lease must retain both its room and its organization/company.
                move = sa.update(RoomFileObject).where(RoomFileObject.id == first["object_id"])
                for fields in (
                    {"room_id": other["room_id"]},
                    {"org_id": other["org_id"], "tenant_id": other["tenant_id"]},
                ):
                    _reject(db, move.values(**fields), "23503")
        _check_non_owner(lab, files)
        with pytest.raises(RuntimeError, match="retention workflow"):
            command.downgrade(config, BEFORE)
        with lab.admin.connect() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            assert set(db.scalars(sa.select(RoomFilePublication.id))) == {
                item["id"] for item in files
            }
