"""Clone empty lab databases from revision-specific PostgreSQL templates.

Upgrading an empty database through the whole Alembic chain costs several seconds, and many
native tests need exactly that state. The first such test on a server migrates one template
database, while the pytest workers that need it too wait; every later one gets
``CREATE DATABASE ... TEMPLATE``. The template lives in the runner-owned container, so removing
the container removes it.

The template name carries a digest of every input that shapes the migrated schema, so a
changed migration can never be served from a stale template. Role-separated labs can share only the
prefix before I-06. Each clone runs the real grants and RLS activation with a fresh login.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, contextmanager
from pathlib import Path

import anyio
import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from anyio.to_thread import run_sync
from sqlalchemy.engine import URL

from alembic import command
from app.config import settings

BACKEND = Path(__file__).resolve().parents[2]
SCHEMA_INPUTS = (
    BACKEND / "alembic" / "versions",
    BACKEND / "alembic" / "env.py",
    BACKEND / "app" / "migrations",
)

_lock = threading.Lock()
PRE_RLS = "i07_tenant_exports"


def schema_inputs_digest(paths: tuple[Path, ...], root: Path = BACKEND) -> str:
    """Hash the ``root``-relative path and bytes of every Python file under ``paths``."""
    digest = hashlib.sha256()
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for path in files:
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def alembic_config(url: URL) -> Config:
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["database_url"] = url.set(drivername="postgresql+asyncpg").render_as_string(
        hide_password=False
    )
    return config


def template_name(head: str, digest: str, *, rls_enabled: bool) -> str:
    """Key the template by head revision, schema-input digest and the RLS migration switch."""
    key = hashlib.sha256(f"{head}\0{digest}\0{rls_enabled}".encode()).hexdigest()
    return "moldy_pg_lane_tpl_" + key[:32]


def _head(config: Config) -> str:
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def upgrade_empty(config: Config, revision: str) -> None:
    """Migrate as if the environment named no setting.

    A migration reads which settings are named, and a test that changes one leaves its name.
    """
    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(settings, "__pydantic_fields_set__", set())
        pool.submit(command.upgrade, config, revision).result()


def _quote(name: str) -> str:
    assert name.replace("_", "").isalnum(), name
    return f'"{name}"'


def _terminate(connection: sa.Connection, database: str) -> None:
    connection.execute(
        sa.text(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = :name AND pid <> pg_backend_pid()"
        ),
        {"name": database},
    )


def _build_template(admin: sa.Engine, source: URL, template: str, revision: str) -> None:
    build = template + "_build"
    with admin.connect() as connection:
        for stale in (build, template):
            connection.execute(sa.text(f"DROP DATABASE IF EXISTS {_quote(stale)} WITH (FORCE)"))
        connection.execute(sa.text(f"CREATE DATABASE {_quote(build)}"))
    try:
        target = source.set(database=build)
        upgrade_empty(alembic_config(target), revision)
        probe = sa.create_engine(target, poolclass=sa.NullPool)
        try:
            with probe.connect() as connection:
                current = connection.scalar(sa.text("SELECT version_num FROM alembic_version"))
        finally:
            probe.dispose()
        assert current == revision, (current, revision)
        with admin.connect() as connection:
            _terminate(connection, build)
            connection.execute(
                sa.text(f"ALTER DATABASE {_quote(build)} RENAME TO {_quote(template)}")
            )
            connection.execute(
                sa.text(
                    f"ALTER DATABASE {_quote(template)} IS_TEMPLATE true ALLOW_CONNECTIONS false"
                )
            )
    except BaseException:
        with admin.connect() as connection:
            connection.execute(sa.text(f"DROP DATABASE IF EXISTS {_quote(build)} WITH (FORCE)"))
        raise


@contextmanager
def _one_builder_per_server(source: URL) -> Iterator[None]:
    """Lock in the database that all workers share: an advisory lock ends at its database."""
    shared = sa.create_engine(source.set(database="postgres"), poolclass=sa.NullPool)
    with shared.connect() as connection:
        connection.execute(sa.text("SELECT pg_advisory_lock(hashtext('moldy_pg_lane_tpl'))"))
        yield


def _ensure_template(admin: sa.Engine, source: URL, revision: str) -> str:
    rls_enabled = bool(settings.db_rls_enabled)
    digest = schema_inputs_digest(SCHEMA_INPUTS)
    template = template_name(revision, digest, rls_enabled=rls_enabled)
    with _lock, _one_builder_per_server(source):
        with admin.connect() as connection:
            ready = connection.scalar(
                sa.text("SELECT datistemplate FROM pg_database WHERE datname = :name"),
                {"name": template},
            )
        if ready is not True:
            _build_template(admin, source, template, revision)
        return template


def _clone(admin: sa.Engine, source: URL, database: str, revision: str) -> None:
    template = _ensure_template(admin, source, revision)
    with admin.connect() as connection:
        connection.execute(
            sa.text(f"CREATE DATABASE {_quote(database)} TEMPLATE {_quote(template)}")
        )


def create_pre_rls_database(admin: sa.Engine, source: URL, database: str) -> None:
    """Clone only the part of the empty schema that has no per-login grants."""
    _clone(admin, source, database, PRE_RLS)


def create_head_database(source: URL, database: str) -> None:
    """Create ``database`` as an empty database already at the Alembic head."""
    assert not settings.migration_database_url, "migration-role labs must run real migrations"
    admin = sa.create_engine(source, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
    try:
        _clone(admin, source, database, _head(alembic_config(source)))
    finally:
        admin.dispose()


@asynccontextmanager
async def off_the_loop[Lab](lab: AbstractContextManager[Lab]) -> AsyncIterator[Lab]:
    """Create and drop the database of ``lab`` in a thread: both stop an event loop for seconds."""
    stack = ExitStack()
    try:
        yield await run_sync(stack.enter_context, lab)
    finally:
        with anyio.CancelScope(shield=True):
            await run_sync(stack.close)
