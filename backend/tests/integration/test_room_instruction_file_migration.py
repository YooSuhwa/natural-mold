"""Room instruction file pins remain scoped and immutable across a PostgreSQL upgrade."""

from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import ProgrammingError

from alembic import command
from app.config import settings
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.test_room_schema_migration import (  # noqa: PLC2701
    Actor,
    _insert_rows,
    _reject,
    _seed_actor,
    _tables,
)

BEFORE = "i78_room_supplements"
TARGET = "i79_room_instruction_files"
TABLE = "room_instruction_files"


def _pin(person: Actor, graph: dict[str, UUID]) -> dict[str, UUID]:
    return {
        "room_id": graph["rooms"],
        "org_id": person.context.org_id,
        "tenant_id": person.context.tenant_id,
        "instruction_version_id": graph["room_instruction_versions"],
        "file_version_id": graph["room_file_versions"],
    }


def _check_rls(lab: RlsLab, pins: sa.Table, expected: list[dict[str, UUID]]) -> None:
    app = sa.create_engine(lab.app_url)
    try:
        with app.begin() as db:
            assert db.scalar(
                sa.text(
                    "SELECT current_user = :role AND NOT rolsuper AND NOT rolbypassrls "
                    "FROM pg_roles WHERE rolname = current_user"
                ),
                {"role": lab.role},
            )
            assert db.scalar(
                sa.text(
                    "SELECT relrowsecurity AND relforcerowsecurity "
                    "AND NOT pg_has_role(relowner,'MEMBER') "
                    "FROM pg_class WHERE oid = 'room_instruction_files'::regclass"
                )
            )
            assert list(db.scalars(sa.select(pins.c.room_id))) == []
            for permission in ("UPDATE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                assert not db.scalar(
                    sa.text("SELECT has_table_privilege(current_user, :table, :privilege)"),
                    {"table": TABLE, "privilege": permission},
                )
        for tenant in (lab.tenant_a, lab.tenant_b):
            with app.begin() as db:
                db.execute(
                    sa.text("SELECT set_config('app.tenant_id', :tenant, true)"),
                    {"tenant": str(tenant)},
                )
                own = {pin["room_id"] for pin in expected if pin["tenant_id"] == tenant}
                assert set(db.scalars(sa.select(pins.c.room_id))) == own
                local = next(pin for pin in expected if pin["tenant_id"] == tenant)
                assert (
                    db.execute(pins.delete().where(pins.c.room_id == local["room_id"])).rowcount
                    == 1
                )
                db.execute(pins.insert().values(**local))
                with pytest.raises(ProgrammingError) as immutable, db.begin_nested():
                    db.execute(
                        pins.update()
                        .where(pins.c.room_id == local["room_id"])
                        .values(file_version_id=pins.c.file_version_id)
                    )
                assert getattr(immutable.value.orig, "sqlstate", None) == "42501"
                foreign = next(pin for pin in expected if pin["tenant_id"] != tenant)
                with pytest.raises(ProgrammingError) as denied, db.begin_nested():
                    db.execute(pins.insert().values(**foreign))
                assert getattr(denied.value.orig, "sqlstate", None) == "42501"
                assert (
                    db.execute(pins.delete().where(pins.c.room_id == foreign["room_id"])).rowcount
                    == 0
                )
    finally:
        app.dispose()


def test_instruction_file_pins_upgrade_retention_and_company_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        actors = [_seed_actor(lab, tenant) for tenant in (lab.tenant_a, lab.tenant_b)]
        with lab.admin.begin() as db:
            tables = _tables(db)
            expected = [
                _pin(actor, _insert_rows(db, tables, actor))
                for actor in actors
                for _room in range(2)
            ]
        instructions = tables["room_instruction_versions"]
        files = tables["room_file_versions"]
        command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            db.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
            pins = sa.Table(TABLE, sa.MetaData(), autoload_with=db, resolve_fks=False)
            assert list(db.scalars(sa.select(pins.c.room_id))) == []
            one, sibling, foreign, _ = expected
            for other in (sibling, foreign):
                for key in ("instruction_version_id", "file_version_id"):
                    _reject(db, pins.insert().values(one | {key: other[key]}), "23503")
            _reject(db, pins.insert().values(one | {"org_id": foreign["org_id"]}), "23503")
            _reject(db, pins.insert().values(one | {"tenant_id": foreign["tenant_id"]}), "23503")
            db.execute(pins.insert(), expected)
            _reject(db, pins.insert().values(**one), "23505")
            _reject(
                db,
                pins.update()
                .where(pins.c.room_id == one["room_id"])
                .values(file_version_id=pins.c.file_version_id),
                "23514",
            )
            _reject(db, files.delete().where(files.c.id == one["file_version_id"]), "23503")
        _check_rls(lab, pins, expected)
        with pytest.raises(RuntimeError, match="Archive pinned Room instruction files"):
            command.downgrade(config, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            assert set(db.scalars(sa.select(pins.c.room_id))) == {
                pin["room_id"] for pin in expected
            }
            db.execute(
                instructions.delete().where(instructions.c.id == one["instruction_version_id"])
            )
            assert (
                db.scalar(sa.select(files.c.id).where(files.c.id == one["file_version_id"]))
                == one["file_version_id"]
            )
            db.execute(tables["rooms"].delete().where(tables["rooms"].c.id == sibling["room_id"]))
            assert set(db.scalars(sa.select(pins.c.room_id))) == {
                pin["room_id"] for pin in expected if pin["tenant_id"] == lab.tenant_b
            }
            db.execute(pins.delete())
        command.downgrade(config, BEFORE)
        with lab.admin.connect() as db:
            assert not sa.inspect(db).has_table(TABLE)
            remaining = set(db.scalars(sa.select(instructions.c.id)))
            assert remaining == {
                pin["instruction_version_id"]
                for pin in expected
                if pin["tenant_id"] == lab.tenant_b
            }
        command.upgrade(config, TARGET)
        with lab.admin.connect() as db:
            assert db.scalar(sa.select(sa.func.count()).select_from(pins)) == 0
