"""Structured execution receipt for the canonical PostgreSQL lane.

When pytest-xdist runs the tests in several workers, every worker measures its own process and
hands the numbers over at its end. The main process follows the tests of all workers and writes
one receipt, which looks the same as for tests that ran one after another.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict, runtime_checkable

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from ci_failure_output import describe_failure  # noqa: E402
from postgres_shards import SHARDS, divide  # noqa: E402

from tests import quarantine  # noqa: E402
from tests.integration_marker_scan import is_integration_file  # noqa: E402

type ProgressPhase = Literal[
    "collection", "start", "setup", "call", "teardown", "finish", "session_finish"
]


class _ProgressState(TypedDict):
    schema_version: int
    sequence: int
    state: Literal["running", "finished"]
    session_elapsed_ns: int
    active_node_id: str | None
    active_phase: ProgressPhase
    completed_node_ids: list[str]
    node_elapsed_ns: dict[str, int]


class _PostgresTestReceipt(TypedDict):
    schema_version: int
    selected_node_ids: list[str]
    executed_node_ids: list[str]
    deselected_node_ids: list[str]
    failed_node_ids: list[str]
    skipped_node_ids: list[str]
    selected_sha256: str
    resource_receipt: dict[str, bool | int] | None
    progress: _ProgressState


class _Measurements(TypedDict):
    """What only a process that runs tests knows."""

    collection_sha256: str
    collection_ms: int
    pauses: list[dict[str, str | int | None]]
    blocks_left: dict[str, int]
    deselected: list[str]
    resources: dict[str, bool | int]


_NEXT_PHASE: dict[str | None, ProgressPhase] = {
    "setup": "call",
    "call": "teardown",
    "teardown": "finish",
}

_selected: list[str] = []
_deselected: list[str] = []
_executed: list[str] = []
_failed: list[str] = []
_skipped: list[str] = []
_quarantined: list[str] = []
_completed: list[str] = []
_node_started_ns: dict[str, int] = {}
_node_elapsed_ns: dict[str, int] = {}
_sequence = 0
_session_started_ns = time.monotonic_ns()
_running: dict[str, ProgressPhase] = {}
_active_node_id: str | None = None
_active_phase: ProgressPhase = "collection"
_is_worker = False
_worker_count = 0
_from_workers: list[_Measurements] = []

_PAUSE_NS = 200_000_000
_pauses: list[dict[str, str | int | None]] = []
_collection_ms = 0
_collection_sha256 = ""
_collection_started_ns = 0
_run_callback = asyncio.Handle._run

_blocks_in_use = 0
_blocks_left: Counter[str] = Counter()


@runtime_checkable
class _WorkerConfig(Protocol):
    workeroutput: dict[str, object]


@runtime_checkable
class _CheckedOutPool(Protocol):
    def checkedout(self) -> int: ...


def _record_pause(kind: Literal["gc", "event_loop"], elapsed_ns: int) -> None:
    if elapsed_ns > _PAUSE_NS:
        _pauses.append(
            {
                "kind": kind,
                "ms": elapsed_ns // 1_000_000,
                "test": _active_node_id,
                "phase": _active_phase,
            }
        )


def _time_garbage_collection(phase: str, _info: dict[str, int]) -> None:
    global _collection_started_ns
    if phase == "start":
        _collection_started_ns = time.monotonic_ns()
    else:
        _record_pause("gc", time.monotonic_ns() - _collection_started_ns)


def _time_callback(self: asyncio.Handle) -> None:
    """Time a callback from outside: a timer would wake the loop and hide a lost wakeup.

    Like the callback itself, let go of the handle, or a failed task lives until the next
    garbage collection.
    """
    started = time.monotonic_ns()
    _run_callback(self)
    del self
    _record_pause("event_loop", time.monotonic_ns() - started)


def _count_blocks_left(next_file: str | None) -> None:
    """When a test file ends, record how many more memory blocks are in use than before it.

    An object takes one block or a few. Counting the objects themselves walks all of them.
    """
    global _blocks_in_use
    from tests.garbage_collection import _collect_garbage

    file = _active_node_id.split("::", 1)[0] if _active_node_id else None
    if file == next_file:
        return
    _collect_garbage()
    in_use = sys.getallocatedblocks()
    if file:
        _blocks_left[file] += in_use - _blocks_in_use
    _blocks_in_use = in_use


def _destination() -> Path | None:
    raw = os.environ.get("MOLDY_PG_TEST_RECEIPT")
    return Path(raw) if raw else None


def _atomic_publish(destination: Path, payload: Mapping[str, object]) -> None:
    descriptor, temporary_raw = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(temporary_raw)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(destination)
        directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def _payload(
    state: Literal["running", "finished"],
    phase: ProgressPhase,
    resource_receipt: dict[str, bool | int] | None,
) -> _PostgresTestReceipt:
    node_bytes = "\n".join(_selected).encode()
    return {
        "schema_version": 1,
        "selected_node_ids": list(_selected),
        "executed_node_ids": sorted(set(_executed)),
        "deselected_node_ids": sorted(set(_deselected)),
        "failed_node_ids": sorted(set(_failed)),
        "skipped_node_ids": sorted(set(_skipped)),
        "selected_sha256": hashlib.sha256(node_bytes).hexdigest(),
        "resource_receipt": resource_receipt,
        "progress": {
            "schema_version": 1,
            "sequence": _sequence,
            "state": state,
            "session_elapsed_ns": max(0, time.monotonic_ns() - _session_started_ns),
            "active_node_id": _active_node_id,
            "active_phase": phase,
            "completed_node_ids": list(_completed),
            "node_elapsed_ns": dict(_node_elapsed_ns),
        },
    }


def _checkpoint(
    phase: ProgressPhase,
    state: Literal["running", "finished"] = "running",
    resource_receipt: dict[str, bool | int] | None = None,
) -> None:
    global _active_phase, _sequence
    _active_phase = phase
    destination = _destination()
    if destination is None or _is_worker:
        return
    _sequence += 1
    _atomic_publish(destination, _payload(state, phase, resource_receipt))


@pytest.fixture(autouse=True)
def _long_product_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a runner that pauses from cutting short work whose time limit the test does not check.

    A test of such a limit sets its own short one.
    """
    monkeypatch.setattr("app.tenancy.limit_alerts.ALERT_TIMEOUT", 30.0)
    monkeypatch.setattr("app.config.settings.memory_recall_statement_timeout_ms", 10_000)
    monkeypatch.setattr("app.authz.outbox.IMMEDIATE_TIMEOUT_SECONDS", 60.0)
    for module in ("ingress", "checkpoint", "egress", "native_delivery", "native_fields"):
        monkeypatch.setattr(f"app.conversation_gate.{module}.INSPECTION_TIMEOUT_SECONDS", 60.0)
    monkeypatch.setattr("app.conversation_gate.korean_detector._METADATA_TIMEOUT_SECONDS", 60.0)
    monkeypatch.setattr("app.agent_runtime.runtime.usage_guard.PREPARE_TIMEOUT", 60.0)
    monkeypatch.setattr(
        "app.agent_runtime.runtime.connection_guard_items.OWNER_NOTIFY_TIMEOUT", 60.0
    )


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests() -> None:
    """Give a worker its own database and folder before the app reads its settings."""
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker is None or "MOLDY_PG_SHARD" not in os.environ:
        return
    for name in ("DATABASE_URL", "DATABASE_URL_SYNC", "INTEGRATION_DATABASE_URL"):
        os.environ[name] += f"_{worker}"
    root = Path(os.environ["MOLDY_TEST_RUN_ROOT"], worker)
    root.mkdir()
    os.environ["MOLDY_TEST_RUN_ROOT"] = str(root)


def pytest_sessionstart(session: pytest.Session) -> None:
    global _active_node_id, _is_worker, _sequence, _session_started_ns, _worker_count
    _selected.clear()
    _deselected.clear()
    _executed.clear()
    _failed.clear()
    _skipped.clear()
    _quarantined.clear()
    _completed.clear()
    _node_started_ns.clear()
    _node_elapsed_ns.clear()
    _running.clear()
    _from_workers.clear()
    _is_worker = isinstance(session.config, _WorkerConfig)
    _worker_count = getattr(session.config.option, "numprocesses", None) or 0
    _active_node_id = None
    _sequence = 0
    _session_started_ns = time.monotonic_ns()
    if _destination() is not None and not _worker_count:
        gc.callbacks.append(_time_garbage_collection)
        asyncio.Handle._run = _time_callback


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Load only the files with tests of this run, a tenth of all."""
    if config.option.markexpr != "integration" or not collection_path.match("test_*.py"):
        return None
    return None if is_integration_file(collection_path) else True


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    global _collection_ms, _collection_sha256
    _collection_ms = (time.monotonic_ns() - _session_started_ns) // 1_000_000
    shard = os.environ.get("MOLDY_PG_SHARD")
    if shard:
        if shard not in SHARDS:
            raise pytest.UsageError(f"Unknown PostgreSQL shard {shard}")
        universe = "\n".join(sorted(item.nodeid for item in items))
        _collection_sha256 = hashlib.sha256(universe.encode()).hexdigest()
        division = divide({item.nodeid.split("::", 1)[0] for item in items})
        items[:] = [item for item in items if division[item.nodeid.split("::", 1)[0]] == shard]
    _selected[:] = sorted(item.nodeid for item in items)
    _checkpoint("collection")


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(ids: list[str]) -> None:
    """Take the tests from a worker: the main process collects none, and xdist compares them."""
    _selected[:] = sorted(ids)
    _checkpoint("collection")


def pytest_deselected(items: list[pytest.Item]) -> None:
    _deselected.extend(
        item.nodeid for item in items if item.get_closest_marker("integration") is not None
    )


def pytest_runtest_logstart(nodeid: str, location: tuple[str, int | None, str]) -> None:
    del location
    if not _worker_count:
        _count_blocks_left(nodeid.split("::", 1)[0])
    _node_started_ns[nodeid] = time.monotonic_ns()
    _mark_phase(nodeid, "start")


def _mark_phase(nodeid: str, phase: ProgressPhase) -> None:
    """Show the test that has run for the longest time, or else the last one to finish."""
    global _active_node_id
    _running[nodeid] = phase
    if phase == "finish":
        del _running[nodeid]
    _active_node_id, phase = next(iter(_running.items()), (nodeid, phase))
    _checkpoint(phase)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    _mark_phase(item.nodeid, "setup")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item: pytest.Item) -> None:
    _mark_phase(item.nodeid, "call")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    del nextitem
    _mark_phase(item.nodeid, "teardown")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    quarantined = quarantine.outcome(report)
    if quarantined:
        _quarantined.append(quarantined)
    if report.when == "call" or quarantined:
        _executed.append(report.nodeid)
    if report.failed:
        _failed.append(report.nodeid)
        print(f"\n{describe_failure(report.nodeid, report.longrepr)}", flush=True)
    if report.skipped and not quarantined:
        _skipped.append(report.nodeid)
    _mark_phase(report.nodeid, _NEXT_PHASE.get(report.when, "finish"))


def pytest_runtest_logfinish(nodeid: str, location: tuple[str, int | None, str]) -> None:
    del location
    started = _node_started_ns.pop(nodeid, time.monotonic_ns())
    _node_elapsed_ns[nodeid] = max(0, time.monotonic_ns() - started)
    if nodeid not in _completed:
        _completed.append(nodeid)
    _mark_phase(nodeid, "finish")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any) -> None:
    """Take over what a worker measured. One that died has nothing to hand over."""
    if measured := getattr(node, "workeroutput", {}).get("measured"):
        _from_workers.append(measured)


def _measure() -> _Measurements:
    _count_blocks_left(None)
    from app import database
    from app.agent_runtime import checkpointer
    from app.services.conversation_run_worker import get_run_task_registry
    from app.services.skill_evaluation_worker import skill_evaluation_worker

    pool = database.engine.pool
    checked_out = pool.checkedout() if isinstance(pool, _CheckedOutPool) else -1
    return {
        "collection_sha256": _collection_sha256,
        "collection_ms": _collection_ms,
        "pauses": _pauses,
        "blocks_left": dict(_blocks_left),
        "deselected": _deselected,
        "resources": {
            "database_checked_out": checked_out,
            "checkpointer_pool_published": checkpointer._pool is not None,
            "checkpointer_published": checkpointer._checkpointer is not None,
            "conversation_tasks_active": len(get_run_task_registry().active_run_ids()),
            "skill_worker_task_active": skill_evaluation_worker._task is not None,
        },
    }


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Write the receipt. A worker that ended without its measurements fails the run."""
    global _active_node_id
    destination = _destination()
    if destination is None:
        return
    measured = _from_workers if _worker_count else [_measure()]
    if isinstance(session.config, _WorkerConfig):
        session.config.workeroutput["measured"] = measured[0]
        return
    if died := max(0, _worker_count - len(measured)):
        print(f"\nFAILED {died} of {_worker_count} test processes died", flush=True)
        session.exitstatus = 1
        if not measured:
            return
    _deselected[:] = [test for part in measured for test in part["deselected"]]
    blocks_left: Counter[str] = Counter()
    for part in measured:
        blocks_left.update(part["blocks_left"])
    resource_receipt = {
        name: max((part["resources"][name] for part in measured), key=abs)
        for name in measured[0]["resources"]
    }
    _atomic_publish(
        destination.with_name("timings.json"),
        {
            "collection_ms": max(part["collection_ms"] for part in measured),
            "pauses": [pause for part in measured for pause in part["pauses"]],
        },
    )
    _atomic_publish(destination.with_name("blocks-left.json"), blocks_left)
    _atomic_publish(destination.with_name("quarantined.json"), {"outcomes": _quarantined})
    destination.with_name("collection.sha256").write_text(measured[0]["collection_sha256"])
    _active_node_id = None
    _checkpoint("session_finish", "finished", resource_receipt)
