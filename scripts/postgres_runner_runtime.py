"""Process, Docker, migration, and pytest adapters for the PostgreSQL runner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, NoReturn

import postgres_runner_process
import psycopg
from postgres_company_suite import company_administration_argv
from postgres_failure_diagnostics import print_failed_output
from postgres_runner_contract import LaneDsns, parse_lane_dsns
from postgres_shards import SHARDS, Shard, worker_count
from psycopg import sql

process_groups_stopped = postgres_runner_process.process_groups_stopped
process_identity_sha256 = postgres_runner_process.process_identity_sha256
run_command = postgres_runner_process.run_command
start_process_scope = postgres_runner_process.start_process_scope

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
BACKEND_ROOT: Final = REPO_ROOT / "backend"
OWNER_LABEL: Final = "dev.moldy.postgres-test-owner"
IMAGE: Final = "postgres:16-alpine"
QUEUE_CONCURRENCY_TARGETS: Final = (
    "tests/integration/test_account_reset_concurrency.py",
    "tests/integration/test_builder_finalization_concurrency.py",
    "tests/integration/test_conversation_queue_concurrency.py",
    "tests/integration/test_team_messages.py",
    "tests/integration/test_team_recovery.py",
    "tests/integration/test_team_split_pg.py",
    "tests/integration/test_mcp_refresh_concurrency.py",
    "tests/integration/test_conversation_job_transaction.py",
    "tests/integration/test_conversation_worker_ownership.py",
    "tests/integration/test_run_wake_postgres.py",
    "tests/integration/test_worker_checkpoint_startup.py",
    "tests/integration/test_committed_stream_postgres.py",
    "tests/integration/test_stored_run_command_rls_postgres.py",
    "tests/integration/test_scheduler_leadership.py",
    "tests/integration/test_agent_stream_delivery_postgres.py",
    "tests/integration/test_run_capacity_concurrency.py",
    "tests/integration/test_chat_steer_concurrency.py",
    "tests/integration/test_ag_ui_v1_read_faults_postgres.py",
    "tests/integration/test_steer_recovery.py",
    (
        "tests/test_chat_steer_checkpoint.py"
        "::test_new_process_recovers_consumed_receipt_and_leaves_prepared_row_unconfirmed"
    ),
)
ExternalScenarioKind = Literal[
    "all",
    "paths",
    Shard,
    "migration-roundtrip",
    "stream-resume",
    "run-lifecycle+stream-resume",
    "queue-concurrency",
    "agent-lifecycle",
    "company-administration",
]
ScenarioKind = Literal[ExternalScenarioKind, "success", "child_failure", "sigint"]


@dataclass(slots=True)
class OwnedContainer:
    owner_token: str
    run_id: str
    name: str
    container_id: str | None = None
    port: int | None = None


class RunnerError(RuntimeError):
    """Stable runner failure code; `output` is for the log and may still hold credentials."""

    def __init__(self, code: str, output: str = "") -> None:
        super().__init__(code)
        self.output = output


def docker_ids() -> set[str]:
    """List the containers that this run must leave alone.

    Labeled peer runners and Moldy's short jobs end on their own, also during a teardown.
    """
    template = '{{.ID}}\t{{.Names}}\t{{json (.Label "' + OWNER_LABEL + '")}}'
    result = run_command(["docker", "ps", "-a", "--no-trunc", "--format", template], timeout=20)
    if result.returncode != 0:
        raise RunnerError("docker_unavailable", result.stderr)
    lasting: set[str] = set()
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or not re.fullmatch(r"[0-9a-f]{64}", fields[0]):
            raise RunnerError("docker_snapshot_invalid")
        container_id, name, encoded_owner = fields
        if re.fullmatch(r"moldy-(?:pg|e2e|browser|inbox)-[0-9a-f]{24}", name) and re.fullmatch(
            r'"[0-9a-f]{64}"', encoded_owner
        ):
            continue
        if re.fullmatch(r"moldy-(?:document|fga-test)-[0-9a-f]{32}", name):
            continue
        lasting.add(container_id)
    return lasting


def ensure_image() -> None:
    """Download a missing image first, so that `docker run` spends its time limit on the start."""
    if run_command(["docker", "image", "inspect", IMAGE], timeout=20).returncode == 0:
        return
    output = ""
    for _attempt in range(3):
        try:
            pulled = run_command(["docker", "pull", IMAGE], timeout=120)
        except subprocess.TimeoutExpired as expired:
            output = str(expired)
            continue
        if pulled.returncode == 0:
            return
        output = pulled.stderr
    raise RunnerError("image_pull_failed", output)


def inspect_identity(container_id: str) -> tuple[str, str] | None:
    result = run_command(
        [
            "docker",
            "inspect",
            "--format",
            f'{{{{.Id}}}} {{{{index .Config.Labels "{OWNER_LABEL}"}}}}',
            container_id,
        ],
        timeout=20,
    )
    if result.returncode != 0:
        return None
    parts = result.stdout.strip().split(" ", 1)
    return (parts[0], parts[1] if len(parts) == 2 else "")


def cleanup_container(owner: OwnedContainer, *, protected_ids: set[str] | None = None) -> bool:
    if owner.container_id is None:
        resolved = run_command(["docker", "inspect", "--format", "{{.Id}}", owner.name], timeout=20)
        if resolved.returncode != 0:
            return True
        owner.container_id = resolved.stdout.strip()
    if protected_ids is not None and owner.container_id in protected_ids:
        return False
    if inspect_identity(owner.container_id) != (owner.container_id, owner.owner_token):
        return False
    result = run_command(["docker", "rm", "-f", owner.container_id], timeout=30)
    return result.returncode == 0 and inspect_identity(owner.container_id) is None


def verify_container_absence(owner: OwnedContainer) -> tuple[bool, bool, bool]:
    if owner.container_id is None:
        return True, True, True
    identity_absent = inspect_identity(owner.container_id) is None
    labeled = run_command(
        ["docker", "ps", "-aq", "--filter", f"label={OWNER_LABEL}={owner.owner_token}"],
        timeout=20,
    )
    label_absent = labeled.returncode == 0 and owner.container_id not in labeled.stdout.splitlines()
    port = run_command(["docker", "port", owner.container_id, "5432/tcp"], timeout=20)
    port_absent = port.returncode != 0
    return identity_absent, label_absent, port_absent


def cleanup_run_root(run_root: Path, device: int, inode: int) -> bool:
    helper = REPO_ROOT / "scripts/cleanup-isolated-root.py"
    result = run_command(
        [
            sys.executable,
            str(helper),
            "cleanup",
            str(run_root),
            str(device),
            str(inode),
        ],
        timeout=30,
    )
    return result.returncode == 0 and result.stdout.strip() == "removed"


def mapped_port(container_id: str, target: int = 5432) -> int:
    result = run_command(["docker", "port", container_id, f"{target}/tcp"], timeout=20)
    match = re.fullmatch(r"127\.0\.0\.1:(\d+)\n?", result.stdout)
    if result.returncode != 0 or match is None:
        raise RunnerError("unsafe_port_mapping")
    return int(match.group(1))


def inspect_storage(container_id: str, owner_token: str) -> tuple[bool, bool]:
    result = run_command(["docker", "inspect", container_id], timeout=20)
    if result.returncode != 0:
        return False, False
    decoded = json.loads(result.stdout)
    if not isinstance(decoded, list) or len(decoded) != 1:
        return False, False
    details = decoded[0]
    tmpfs = details.get("HostConfig", {}).get("Tmpfs", {})
    labels = details.get("Config", {}).get("Labels", {})
    ports = details.get("NetworkSettings", {}).get("Ports", {}).get("5432/tcp")
    storage_owned = "/var/lib/postgresql/data" in tmpfs
    identity_owned = labels.get(OWNER_LABEL) == owner_token
    loopback_port = (
        isinstance(ports, list) and len(ports) == 1 and ports[0].get("HostIp") == "127.0.0.1"
    )
    return storage_owned and identity_owned, loopback_port


def build_docker_run_argv(
    owner: OwnedContainer, *, disk: str = "512m", server_options: tuple[str, ...] = ()
) -> list[str]:
    return [
        "docker",
        "run",
        "-d",
        "--name",
        owner.name,
        "--label",
        f"{OWNER_LABEL}={owner.owner_token}",
        "--tmpfs",
        f"/var/lib/postgresql/data:rw,noexec,nosuid,size={disk}",
        "-p",
        "127.0.0.1::5432",
        "-e",
        "POSTGRES_USER=runner",
        "-e",
        "POSTGRES_PASSWORD",
        "-e",
        "POSTGRES_DB=postgres",
        IMAGE,
        *server_options,
    ]


def build_docker_env(password: str) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": password}


def wait_ready(container_id: str, dsn: str) -> str:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        ready = run_command(
            [
                "docker",
                "exec",
                container_id,
                "pg_isready",
                "-U",
                "runner",
                "-d",
                "postgres",
            ],
            timeout=5,
        )
        if ready.returncode == 0:
            try:
                with psycopg.connect(dsn, connect_timeout=2) as connection:
                    version = connection.execute("SHOW server_version_num").fetchone()
                    if version is not None and str(version[0]).startswith("16"):
                        return str(version[0])
            except psycopg.Error:
                pass
        time.sleep(0.2)
    raise RunnerError("postgres_not_ready")


def copy_database(container_id: str, admin_url: str, database: str, workers: int) -> None:
    """Give every worker its own copy, and lock the original so that nobody shares it."""
    template = sql.Identifier(database)
    try:
        with psycopg.connect(admin_url, autocommit=True) as connection:
            connection.execute(
                sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(template)
            )
            for number in range(workers):
                copy = sql.Identifier(f"{database}_gw{number}")
                connection.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(copy, template))
    except psycopg.Error as error:
        logs = run_command(["docker", "logs", "--tail", "50", container_id], timeout=20)
        output = f"{error}\n{logs.stdout}{logs.stderr}"
        raise RunnerError("worker_database_failed", output) from error


def _fingerprint(dsn: str) -> str:
    query = """SELECT table_schema, table_name, column_name, data_type
               FROM information_schema.columns
               WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
               ORDER BY 1, 2, ordinal_position"""
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        rows = connection.execute(query).fetchall()
    return hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()


def _alembic(env: dict[str, str], failure: str, *arguments: str, timeout: float = 120) -> str:
    executable = str(BACKEND_ROOT / ".venv/bin/alembic")
    result = run_command([executable, *arguments], env=env, timeout=timeout)
    if result.returncode != 0:
        raise RunnerError(failure, result.stdout + result.stderr)
    return result.stdout


def alembic_state(env: dict[str, str]) -> tuple[str, str, str, bool]:
    heads = _alembic(env, "alembic_head_count", "heads")
    head_lines = [line.split()[0] for line in heads.splitlines() if "(head)" in line]
    if len(head_lines) != 1:
        raise RunnerError("alembic_head_count", heads)
    head = head_lines[0]
    _alembic(env, "alembic_upgrade_failed", "upgrade", "head", timeout=180)
    current = _alembic(env, "alembic_current_mismatch", "current")
    if head not in current:
        raise RunnerError("alembic_current_mismatch", current)
    fingerprint = _fingerprint(env["DATABASE_URL_SYNC"])
    _alembic(env, "alembic_second_upgrade_failed", "upgrade", "head", timeout=180)
    second_current = run_command([str(BACKEND_ROOT / ".venv/bin/alembic"), "current"], env=env)
    unchanged = second_current.returncode == 0 and head in second_current.stdout
    unchanged = unchanged and fingerprint == _fingerprint(env["DATABASE_URL_SYNC"])
    return head, head, fingerprint, unchanged


def alembic_migration_roundtrip(
    env: dict[str, str], expected_head: str, expected_fingerprint: str
) -> bool:
    """Downgrade one revision and restore the exact disposable-lane schema."""
    executable = str(BACKEND_ROOT / ".venv/bin/alembic")
    downgrade = run_command([executable, "downgrade", "-1"], env=env, timeout=180)
    if downgrade.returncode != 0:
        return False
    previous = run_command([executable, "current"], env=env)
    if previous.returncode != 0 or expected_head in previous.stdout:
        return False
    upgrade = run_command([executable, "upgrade", "head"], env=env, timeout=180)
    if upgrade.returncode != 0:
        return False
    current = run_command([executable, "current"], env=env)
    return (
        current.returncode == 0
        and expected_head in current.stdout
        and _fingerprint(env["DATABASE_URL_SYNC"]) == expected_fingerprint
    )


def _pytest_env(run_root: Path) -> dict[str, str]:
    """Pass on only what the tests need. Without CI, pytest shortens failure messages."""
    allowed = {"PATH", "TMPDIR", "LANG", "LC_ALL", "TZ", "HOME", "USER", "LOGNAME", "CI"}
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update(
        {
            "MOLDY_DISABLE_ENV_FILE": "true",
            "PYTHON_DOTENV_DISABLED": "1",
            "MOLDY_TEST_RUN_ROOT": str(run_root),
        }
    )
    return env


def lane_env(dsns: LaneDsns, run_root: Path, receipt: Path) -> dict[str, str]:
    env = _pytest_env(run_root)
    env.update(
        {
            "DATABASE_URL": dsns.async_url,
            "DATABASE_URL_SYNC": dsns.sync_url,
            "INTEGRATION_DATABASE_URL": dsns.integration_url,
            "MOLDY_PG_TEST_RECEIPT": str(receipt),
            "CHECKPOINTER_POOL_MIN_SIZE": "1",
            "CHECKPOINTER_POOL_MAX_SIZE": "2",
        }
    )
    return env


def _refuse(reason: str) -> NoReturn:
    print(reason, file=sys.stderr)
    raise SystemExit(64)


def choose_tests(requested: list[str]) -> list[str]:
    """Turn what a person types or copies from a log into pytest targets, or say what is wrong."""
    targets = []
    for given in requested:
        name, separator, test = given.partition("::")
        places = [folder / name for folder in (Path.cwd(), REPO_ROOT, BACKEND_ROOT)]
        file = next((place.resolve() for place in places if place.exists()), None)
        if file is None:
            _refuse(f"{name}: 없는 파일입니다. 지금 폴더, 저장소 루트, backend/에서 찾아봤습니다.")
        if not file.is_relative_to(REPO_ROOT):
            _refuse(f"{name}: 저장소 밖에 있는 파일입니다. 이 저장소의 테스트만 돌립니다.")
        if file.is_dir():
            _refuse(f"{name}: 폴더입니다. 돌릴 테스트 파일을 적어 주세요.")
        if file.suffix != ".py" or not file.is_relative_to(BACKEND_ROOT / "tests"):
            _refuse(f"{name}: backend/tests의 테스트 파일이 아닙니다.")
        targets.append(f"{file.relative_to(BACKEND_ROOT).as_posix()}{separator}{test}")
    files = dict.fromkeys(target.partition("::")[0] for target in targets)
    pytest = str(BACKEND_ROOT / ".venv/bin/pytest")
    with tempfile.TemporaryDirectory(prefix=".moldy-test-run.pg-") as run_root:
        try:
            collected = run_command(
                [pytest, "-q", "--collect-only", *files, "-m", "integration"],
                env=_pytest_env(Path(run_root)),
            )
        except subprocess.TimeoutExpired as slow:
            _refuse(
                f"테스트를 찾는 데 {slow.timeout:.0f}초가 넘게 걸려 멈췄습니다. "
                "데이터베이스는 띄우지 않았습니다. 컴퓨터가 바쁘면 잠시 뒤에 다시 돌려 주세요. "
                "그래도 멈추면 이 파일들이 불러올 때 오래 걸리는 일을 하는지 확인해 주세요: "
                f"{' '.join(files)}"
            )
    if collected.returncode not in {0, 5}:
        print_failed_output(collected.stdout + collected.stderr)
        _refuse("테스트 파일을 불러오지 못해 데이터베이스를 띄우지 않았습니다.")
    found = collected.stdout.splitlines()
    for target in targets:
        if any(line == target or line.startswith((f"{target}::", f"{target}[")) for line in found):
            continue
        if "::" in target:
            _refuse(f"{target}: 이런 이름의 PostgreSQL 통합 테스트가 없습니다.")
        _refuse(
            f"{target}: PostgreSQL 통합 테스트가 없는 파일입니다. "
            "단위 테스트는 backend/에서 uv run pytest로 돌립니다."
        )
    return targets


def run_test_child(env: dict[str, str], kind: ScenarioKind, *targets: str) -> tuple[int, str]:
    """Whoever names a test with "paths" wants to see it fail, even where xfail excuses it."""
    commands = {
        "all": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            "tests",
            "-m",
            "integration",
        ],
        "paths": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            "--runxfail",
            *targets,
            "-m",
            "integration",
        ],
        "stream-resume": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            "tests/integration/test_ag_ui_v1_read_faults_postgres.py",
            "tests/authz/test_ag_ui_read_access_integration.py",
            "-m",
            "integration",
        ],
        "run-lifecycle+stream-resume": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            "tests/integration/test_conversation_run_lifecycle.py",
            "tests/integration/test_ag_ui_v1_read_faults_postgres.py",
            "tests/authz/test_ag_ui_read_access_integration.py",
            "-m",
            "integration",
        ],
        "queue-concurrency": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            *QUEUE_CONCURRENCY_TARGETS,
            "-m",
            "integration",
        ],
        "agent-lifecycle": [
            str(BACKEND_ROOT / ".venv/bin/pytest"),
            "-q",
            "-p",
            "tests.postgres_execution_plugin",
            "tests/authz/test_agent_lifecycle_fixture.py",
            "tests/integration/test_agent_lifecycle_locking.py",
            "tests/integration/test_agent_lifecycle_migration.py",
            "tests/authz/test_agent_lifecycle_migration_integration.py",
            "tests/authz/test_agent_lifecycle_retention_constraints_integration.py",
            "tests/integration/test_agent_lifecycle_run_ownership.py",
            "tests/integration/test_agent_lifecycle_archive.py",
            "tests/integration/test_agent_deletion_lifecycle.py",
            "tests/integration/test_conversation_history_snapshot.py",
            "tests/integration/test_agent_lifecycle_secondary_fences.py",
            "tests/integration/test_agent_lifecycle_chat_races.py",
            "tests/integration/test_agent_lifecycle_api_races.py",
            "tests/integration/test_agent_lifecycle_trigger_races.py",
            "tests/authz/test_agentless_history_integration.py",
            "tests/authz/test_agent_purge_http_integration.py",
            "tests/integration/test_agent_purge_retention.py",
            "tests/integration/test_agent_purge_races.py",
            "tests/integration/test_agent_lifecycle_end_to_end.py",
            "-m",
            "integration",
        ],
        "company-administration": company_administration_argv(
            str(BACKEND_ROOT / ".venv/bin/pytest")
        ),
        "success": [sys.executable, "-c", "raise SystemExit(0)"],
        "child_failure": [sys.executable, "-c", "raise SystemExit(23)"],
        "sigint": [
            sys.executable,
            "-c",
            "import os,signal;os.kill(os.getpid(),signal.SIGINT)",
        ],
    }
    timeout = {"all": 1800, "paths": 1800, "company-administration": 1200}.get(kind, 600)
    if kind in SHARDS:
        command = commands["all"]
        if (workers := worker_count(kind)) > 1:
            options = ("--dist", "worksteal", "--max-worker-restart", "0")
            command = [*command, "-n", str(workers), *options]
        env = {**env, "MOLDY_PG_SHARD": kind}
        timeout = 1800
    else:
        command = commands[kind]
    result = run_command(command, env=env, timeout=timeout)
    target = parse_lane_dsns(
        LaneDsns(
            env["DATABASE_URL"],
            env["DATABASE_URL_SYNC"],
            env["INTEGRATION_DATABASE_URL"],
        )
    )
    output = (result.stdout + result.stderr).replace(target.password, "[redacted]")
    return (
        130 if kind == "sigint" and result.returncode == -signal.SIGINT else result.returncode
    ), output
