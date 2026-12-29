import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_USERS = ("backend", "worker", "run-worker")
APP_SERVICES = (*ARCHIVE_USERS, "llm-authz")


def _deployment(*, tls: bool) -> dict[str, Any]:
    config = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    if tls:
        overlay = yaml.safe_load((ROOT / "docker-compose.tls.yml").read_text())
        for name in (*APP_SERVICES, "migrate", "authz-bootstrap"):
            base = config["services"][name]
            override = overlay["services"].get(name, {})
            config["services"][name] = {
                **base,
                **override,
                "environment": base["environment"] | override.get("environment", {}),
                "depends_on": base["depends_on"] | override.get("depends_on", {}),
                "volumes": base["volumes"] + override.get("volumes", []),
            }
    return config


def _mounts(service: dict[str, Any]) -> dict[str, tuple[str, str]]:
    targets = {}
    for mount in service["volumes"]:
        source, _, target = mount.rpartition(":/")
        if source:
            directory, _, mode = target.partition(":")
            targets[f"/{directory}"] = (source, mode or "rw")
    return targets


@pytest.mark.parametrize("tls", [False, True])
def test_compose_database_roles_and_certificate_verification(tls: bool) -> None:
    services = _deployment(tls=tls)["services"]
    for name in (*APP_SERVICES, "migrate", "authz-bootstrap"):
        service = services[name]
        env = service["environment"]
        runtime = make_url(env["DATABASE_URL"])
        sync = make_url(env["DATABASE_URL_SYNC"])
        assert runtime.drivername == "postgresql+asyncpg", name
        assert sync.drivername == "postgresql", name
        assert runtime.username == sync.username == "moldy_app", name
        for connection in (runtime, sync):
            assert (connection.host, connection.port, connection.database) == (
                "postgres",
                5432,
                "moldy",
            ), name
        if name in APP_SERVICES:
            assert not env.get("MIGRATION_DATABASE_URL"), name
        else:
            migration = make_url(env["MIGRATION_DATABASE_URL"])
            assert migration.username == "moldy", name
            assert migration.drivername == runtime.drivername, name
            assert (migration.host, migration.port, migration.database) == (
                runtime.host,
                runtime.port,
                runtime.database,
            ), name
            if tls:
                assert migration.query.get("ssl") == "verify-full", name
        if tls:
            assert runtime.query.get("ssl") == "verify-full", name
            assert sync.query.get("sslmode") == "verify-full", name
            assert sync.query.get("sslrootcert") == env["PGSSLROOTCERT"] == "/certs/ca.crt", name
            assert _mounts(service)["/certs"][1] == "ro", name


@pytest.mark.parametrize("tls", [False, True])
def test_compose_prepares_the_app_role_before_upgrade_and_startup(tls: bool) -> None:
    services = _deployment(tls=tls)["services"]
    shell, flags, script = services["migrate"]["command"]
    assert shell == "sh" and "e" in flags and "c" in flags
    commands = [shlex.split(line, comments=True) for line in script.splitlines()]
    prepare = next(
        i
        for i, args in enumerate(commands)
        if args[-3:] == ["python", "-m", "scripts.ensure_app_role"]
    )
    upgrade = next(
        i for i, args in enumerate(commands) if args[-3:] == ["alembic", "upgrade", "head"]
    )
    assert prepare < upgrade
    for name in (*APP_SERVICES, "authz-bootstrap"):
        assert (
            services[name]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
        ), name


@pytest.mark.parametrize("tls", [False, True])
def test_compose_shares_the_writable_audit_archive_at_the_configured_path(tls: bool) -> None:
    config = _deployment(tls=tls)
    assert "audit_archive" in config["volumes"]
    for name in ARCHIVE_USERS:
        service = config["services"][name]
        directory = service["environment"]["AUDIT_ARCHIVE_DIR"]
        assert directory == "/var/lib/moldy-audit", name
        assert _mounts(service)[directory] == (
            "${MOLDY_AUDIT_ARCHIVE_VOLUME:-audit_archive}",
            "rw",
        ), name


def test_documented_commands_start_through_the_entrypoint_that_loads_the_secrets() -> None:
    services = _deployment(tls=False)["services"]
    started = {name for name, service in services.items() if "moldy-env" in _entrypoint(service)}
    assert {*APP_SERVICES, "migrate"} <= started
    documents = [ROOT / "README.md", ROOT / "README_KO.md", *(ROOT / "docs").glob("*.md")]
    skipped = [
        f"{path.relative_to(ROOT)}: {match[0]}"
        for path in documents
        for match in re.finditer(r"docker compose exec (?:-\S+ )*(\S+)", path.read_text())
        if match[1] in started
    ]
    assert not skipped, "Use `docker compose run --rm <service> ...` instead:\n" + "\n".join(
        skipped
    )


def _entrypoint(service: dict[str, Any]) -> list[str]:
    value = service.get("entrypoint") or []
    return value if isinstance(value, list) else [value]
