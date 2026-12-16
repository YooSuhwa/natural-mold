from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.config import settings
from app.database import Base
from app.migrations.sqlite_batch import apply_sqlite_migrations
from app.models import *  # noqa: F403 — ensure all models are imported

config = context.config
database_url = config.attributes.get(
    "database_url", settings.migration_database_url or settings.database_url
)
config.set_main_option("sqlalchemy.url", database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    def migrate() -> None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            # m82 creates a company even on an empty database. Capture the starting
            # revision before later migrations can mistake it for an existing customer.
            config.attributes["fresh_install"] = not context.get_context().get_current_heads()
            context.run_migrations()

    if connection.dialect.name == "sqlite":
        apply_sqlite_migrations(connection, migrate)
    else:
        migrate()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
