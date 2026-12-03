"""Preserve referencing rows when Alembic recreates a SQLite parent table."""

from collections.abc import Callable

from sqlalchemy.engine import Connection


def apply_sqlite_migrations(connection: Connection, migrate: Callable[[], None]) -> None:
    """Run the revision chain atomically on the dedicated migration connection.

    SQLite's DROP TABLE runs ON DELETE CASCADE during a batch rebuild. Its foreign_keys
    pragma can only be changed outside a transaction. Retain the connection's setting
    and validate the finished schema before making any DDL or row changes permanent.
    """
    if connection.in_transaction():
        raise RuntimeError("SQLite migrations require a fresh migration connection")
    foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
    connection.commit()
    try:
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        if connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one():
            raise RuntimeError("Could not suspend SQLite foreign keys for the batch migration")
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        migrate()
        if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
            raise RuntimeError("SQLite migration left an invalid foreign key")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.exec_driver_sql(
            "PRAGMA foreign_keys = ON" if foreign_keys else "PRAGMA foreign_keys = OFF"
        )
        connection.commit()
