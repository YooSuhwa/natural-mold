"""Every PostgreSQL test file runs in one shard, and the time-sensitive ones in the serial shard."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration_marker_scan import integration_modules
from tests.project_gate_wave_support import load_module
from tests.test_flaky_patterns import Source, _polls, fixed_sleeps

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SHORT_SECONDS = 3
SQL_LIMIT = re.compile(r"(?:lock|statement)_timeout\s*(?:=|TO)\s*'?(\d+)\s*(ms|s|min)?")
SQL_SECONDS = {"": 0.001, "ms": 0.001, "s": 1, "min": 60}

LIMIT_THAT_HAS_TO_RUN_OUT = {
    "tests/authz/test_backfill_lock_integration.py",
    "tests/authz/test_scope_migrations_integration.py",
    "tests/integration/test_conversation_gate_version_lock.py",
    "tests/integration/test_conversation_run_delete_races.py",
}

shards = load_module("postgres_shards")


def _limits(source: Source) -> Iterator[float]:
    """Yield the limits that test_flaky_patterns.py does not see, in seconds."""
    for node in source.nodes:
        match node:
            case ast.Constant(value=str(text)):
                yield from (int(n) * SQL_SECONDS[unit] for n, unit in SQL_LIMIT.findall(text))
            case ast.keyword(arg=str(name), value=value) if "timeout" in name:
                if not any(map(_polls, source.around(node))):
                    yield source.seconds(value)
            case ast.Call(func=ast.Attribute(attr="setattr"), args=[*_, name, value]):
                if "timeout" in str(source.value(name)).lower():
                    yield source.seconds(value)


def _depends_on_time(text: str) -> bool:
    source = Source(text, postgres=True)
    return any(fixed_sleeps(source)) or any(0 < s <= SHORT_SECONDS for s in _limits(source))


def _code(file: str) -> Iterator[str]:
    """Yield a test file, and what it imports from each other test file."""
    text = (BACKEND_ROOT / file).read_text()
    yield text
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        helpers = BACKEND_ROOT / f"{node.module.replace('.', '/')}.py"
        if node.module.startswith("tests.") and helpers.is_file():
            names = {alias.name for alias in node.names}
            used = [
                part
                for part in ast.parse(helpers.read_text()).body
                if isinstance(part, ast.Assign | ast.AnnAssign)
                or getattr(part, "name", None) in names
            ]
            yield ast.unparse(ast.Module(used, []))


def test_time_sensitive_files_are_in_the_list() -> None:
    files = integration_modules(BACKEND_ROOT)
    listed = shards.time_sensitive_files()
    found = {file for file in files if any(map(_depends_on_time, _code(file)))}
    problems = [
        f"{file}: 이 파일이나 여기서 가져다 쓰는 도우미에 3초 이하의 제한이나 정해진 시간의 "
        "sleep이 있어, 컴퓨터가 바쁘면 실패하거나 결함을 놓칠 수 있습니다. 제한은 30초로 늘리고 "
        "sleep은 조건을 기다리게 고치세요. 고칠 수 없으면 "
        "tests/integration/time_sensitive.txt에 적어 한 번에 하나씩 돌게 합니다."
        for file in sorted(found - listed - LIMIT_THAT_HAS_TO_RUN_OUT)
    ]
    problems += [
        f"{file}: PostgreSQL 테스트 파일이 아닙니다. time_sensitive.txt에서 지우세요."
        for file in sorted(listed - files)
    ]
    if problems:
        pytest.fail("\n".join(problems), pytrace=False)


@pytest.mark.parametrize(
    "text",
    [
        "async def test():\n    await asyncio.sleep(0.5)",
        "db.execute(text(\"SET LOCAL lock_timeout = '2s'\"))",
        "db.execute(text(f\"SET lock_timeout TO {role} '300ms'; SET statement_timeout = 3000\"))",
        "create_async_engine(url, pool_timeout=0.5)",
        "WAIT = 2\nmonkeypatch.setattr(limit_alerts, 'ALERT_TIMEOUT', WAIT)",
        "monkeypatch.setattr('app.tenancy.limit_alerts.ALERT_TIMEOUT', 0.3)",
    ],
)
def test_a_short_time_is_noticed(text: str) -> None:
    assert _depends_on_time(text)


@pytest.mark.parametrize(
    "text",
    [
        "db.execute(text(\"SET LOCAL lock_timeout = '30s'\"))",
        "create_async_engine(url, pool_timeout=30)",
        "monkeypatch.setattr(limit_alerts, 'ALERT_TIMEOUT', 30)",
        "row.expires_at = now - timedelta(seconds=1)",
        "while not ready:\n    ready = httpx.get(url, timeout=1).is_success",
    ],
)
def test_a_long_limit_is_accepted(text: str) -> None:
    assert not _depends_on_time(text)


@pytest.mark.parametrize(("helper", "noticed"), [("blocked", True), ("finished", False)])
def test_a_short_time_in_an_imported_helper_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, helper: str, noticed: bool
) -> None:
    monkeypatch.setitem(globals(), "BACKEND_ROOT", tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/helpers.py").write_text(
        "WAIT = 0.5\n"
        "async def blocked(task):\n    await asyncio.sleep(WAIT)\n    assert not task.done()\n"
        "async def finished(task):\n    await asyncio.wait_for(task, 30)\n"
    )
    (tmp_path / "tests/test_x.py").write_text(f"from tests.helpers import {helper}\n")

    assert any(map(_depends_on_time, _code("tests/test_x.py"))) is noticed


def test_every_file_runs_once_and_the_shards_take_as_long() -> None:
    files = integration_modules(BACKEND_ROOT)
    seconds = json.loads(shards.DURATIONS.read_text())
    division = shards.divide(files)
    assert division == shards.divide(sorted(files, reverse=True))
    assert division.keys() == files
    assert {file for file in files if division[file] == shards.SERIAL} == (
        shards.time_sensitive_files()
    )
    load = {
        shard: sum(seconds.get(file, 0) for file in files if division[file] == shard)
        for shard in shards.SHARDS
        if shard != shards.SERIAL
    }
    assert max(load.values()) < 1.2 * min(load.values()), (
        f"묶음마다 걸리는 시간이 고르지 않습니다: {load}. scripts/postgres_shards.py의 안내대로 "
        "durations.json을 다시 만드세요."
    )


def test_a_file_without_a_recorded_time_counts_as_a_usual_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    durations, sensitive = tmp_path / "durations.json", tmp_path / "time_sensitive.txt"
    durations.write_text(json.dumps({"long": 60, "a": 20, "b": 20, "c": 20, "gone": 1}))
    sensitive.write_text("# why\nraces\n\ngone\n")
    monkeypatch.setattr(shards, "DURATIONS", durations)
    monkeypatch.setattr(shards, "TIME_SENSITIVE", sensitive)

    division = shards.divide(["a", "b", "c", "long", "new", "races"])

    assert division == {
        "races": "shard-4",
        "long": "shard-1",
        "a": "shard-2",
        "b": "shard-3",
        "c": "shard-2",
        "new": "shard-3",
    }


def test_recording_replaces_the_times_of_a_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("test_a.py", "test_b.py", "test_c.py"):
        (tmp_path / "tests/rooms").mkdir(parents=True, exist_ok=True)
        (tmp_path / "tests/rooms" / name).touch()
    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({"tests/rooms/test_c.py": 7.5, "tests/test_gone.py": 3}))
    monkeypatch.setattr(shards, "BACKEND", tmp_path)
    monkeypatch.setattr(shards, "DURATIONS", durations)
    digest = load_module("ci_timings").digest
    parts = []
    for number, times in enumerate(({"test_a.py": 1_250_000_000}, {"test_b.py": 90_000_000_000})):
        parts.append(tmp_path / f"part-{number}.json")
        rows = {digest(f"tests/rooms/{name}"): ns for name, ns in times.items()}
        parts[-1].write_text(json.dumps({"files_ns": rows}))

    shards.record(parts)

    assert json.loads(durations.read_text()) == {
        "tests/rooms/test_a.py": 1.2,
        "tests/rooms/test_b.py": 90.0,
        "tests/rooms/test_c.py": 7.5,
    }


def test_one_variable_goes_back_to_one_test_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOLDY_PG_WORKERS", raising=False)
    kinds = (*shards.SHARDS, "all", "paths")
    assert [shards.worker_count(kind) for kind in kinds] == [4, 4, 4, 1, 1, 1]
    monkeypatch.setenv("MOLDY_PG_WORKERS", "1")
    assert {shards.worker_count(kind) for kind in kinds} == {1}
