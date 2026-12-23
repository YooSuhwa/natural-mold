"""Durable structural progress receipts for forcibly terminated pytest children."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import socket
import subprocess
import sys
import weakref
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))

from postgres_progress_receipt import (  # noqa: E402
    ProgressReceiptError,
    load_progress_receipt,
)

_SECRET = "postgresql://runner:progress-secret@127.0.0.1/private"


def _child_environment(receipt: Path) -> dict[str, str]:
    allowed = {"PATH", "TMPDIR", "LANG", "LC_ALL", "TZ", "HOME", "USER", "LOGNAME"}
    environment = {key: value for key, value in os.environ.items() if key in allowed}
    environment.update(
        {
            "MOLDY_DISABLE_ENV_FILE": "true",
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "MOLDY_PG_TEST_RECEIPT": str(receipt),
            "DUMMY_PROGRESS_SECRET": _SECRET,
        }
    )
    return environment


def _pytest_command(test_file: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--rootdir",
        str(BACKEND_ROOT),
        "-p",
        "tests.postgres_execution_plugin",
        str(test_file),
    ]


def test_completed_child_preserves_normal_receipt_contract(tmp_path: Path) -> None:
    test_file = tmp_path / "test_progress_complete.py"
    receipt = tmp_path / "complete-receipt.json"
    test_file.write_text("def test_complete():\n    assert True\n", encoding="utf-8")

    child = subprocess.run(
        _pytest_command(test_file),
        cwd=BACKEND_ROOT,
        env=_child_environment(receipt),
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )

    assert child.returncode == 0, child.stderr
    payload = load_progress_receipt(receipt, require_finished=True)
    assert len(payload["selected_node_ids"]) == 1
    assert payload["selected_node_ids"] == payload["executed_node_ids"]
    assert payload["failed_node_ids"] == []
    assert payload["skipped_node_ids"] == []
    assert payload["progress"]["state"] == "finished"
    assert payload["progress"]["completed_node_ids"] == payload["selected_node_ids"]
    assert payload["resource_receipt"] == {
        "database_checked_out": 0,
        "checkpointer_pool_published": False,
        "checkpointer_published": False,
        "conversation_tasks_active": 0,
        "skill_worker_task_active": False,
    }


def test_child_records_the_test_that_a_long_pause_interrupted(tmp_path: Path) -> None:
    test_file = tmp_path / "test_pauses.py"
    receipt = tmp_path / "receipt.json"
    test_file.write_text(
        "import asyncio\n"
        "import gc\n"
        "import time\n"
        "class SlowToCollect:\n"
        "    def __init__(self):\n"
        "        self.cycle = self\n"
        "    def __del__(self):\n"
        "        time.sleep(0.3)\n"
        "def test_slow_collection():\n"
        "    SlowToCollect()\n"
        "    gc.collect()\n"
        "async def block():\n"
        "    time.sleep(0.3)\n"
        "def test_blocked_loop():\n"
        "    asyncio.run(block())\n"
        "async def idle():\n"
        "    await asyncio.sleep(0.3)\n"
        "    assert not asyncio.get_running_loop()._scheduled, 'only the test sets timers'\n"
        "def test_idle_loop():\n"
        "    asyncio.run(idle())\n",
        encoding="utf-8",
    )

    subprocess.run(
        _pytest_command(test_file),
        cwd=BACKEND_ROOT,
        env=_child_environment(receipt),
        capture_output=True,
        timeout=240,
        check=True,
    )

    timings = json.loads((tmp_path / "timings.json").read_text())
    inside = {
        (pause["kind"], pause["test"].rpartition("::")[2])
        for pause in timings["pauses"]
        if pause["phase"] == "call" and pause["ms"] >= 300
    }
    assert inside == {("gc", "test_slow_collection"), ("event_loop", "test_blocked_loop")}
    assert timings["collection_ms"] > 0
    assert all(pause["ms"] >= 200 for pause in timings["pauses"])


def test_child_records_how_much_memory_each_file_leaves_in_use(tmp_path: Path) -> None:
    bodies = {
        "test_1_starts.py": "def test_starts():\n    pass\n",
        "test_2_keeps.py": "kept = []\n"
        "def test_keeps():\n"
        "    kept.extend([] for _ in range(50_000))\n",
        "test_3_frees.py": "def test_frees():\n"
        "    cycles = [[] for _ in range(50_000)]\n"
        "    for cycle in cycles:\n"
        "        cycle.append(cycles)\n",
    }
    for name, body in bodies.items():
        (tmp_path / name).write_text(body, encoding="utf-8")

    subprocess.run(
        _pytest_command(tmp_path),
        cwd=BACKEND_ROOT,
        env=_child_environment(tmp_path / "receipt.json"),
        capture_output=True,
        timeout=240,
        check=True,
    )

    left = json.loads((tmp_path / "blocks-left.json").read_text())
    by_file = {Path(name).name: blocks for name, blocks in left.items()}
    assert by_file.keys() == bodies.keys()
    assert by_file["test_2_keeps.py"] > 49_000
    assert by_file["test_3_frees.py"] < 1_000


def test_child_lengthens_product_limits_that_a_test_does_not_set(tmp_path: Path) -> None:
    test_file = tmp_path / "test_limits.py"
    test_file.write_text(
        "import pytest\n"
        "from app.authz import outbox\n"
        "from app.config import settings\n"
        "from app.conversation_gate import ingress, korean_detector\n"
        "from app.tenancy import limit_alerts\n"
        "def limits():\n"
        "    return (\n"
        "        limit_alerts.ALERT_TIMEOUT,\n"
        "        settings.memory_recall_statement_timeout_ms,\n"
        "        outbox.IMMEDIATE_TIMEOUT_SECONDS,\n"
        "        ingress.INSPECTION_TIMEOUT_SECONDS,\n"
        "        korean_detector._METADATA_TIMEOUT_SECONDS,\n"
        "    )\n"
        "def test_long():\n"
        "    assert limits() == (30, 10_000, 60, 60, 60)\n"
        "class TestShort:\n"
        "    @pytest.fixture(autouse=True)\n"
        "    def short(self, monkeypatch):\n"
        "        monkeypatch.setattr(limit_alerts, 'ALERT_TIMEOUT', 0.3)\n"
        "    def test_short(self):\n"
        "        assert limits() == (0.3, 10_000, 60, 60, 60)\n",
        encoding="utf-8",
    )

    child = subprocess.run(
        _pytest_command(test_file),
        cwd=BACKEND_ROOT,
        env=_child_environment(tmp_path / "receipt.json"),
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )

    assert child.returncode == 0, child.stdout


def test_timed_task_that_fails_is_freed_without_garbage_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.postgres_execution_plugin import _time_callback

    resources: list[weakref.ref[set[int]]] = []

    async def fail() -> None:
        resource: set[int] = set()
        resources.append(weakref.ref(resource))
        raise ValueError

    async def run() -> None:
        await asyncio.gather(fail(), return_exceptions=True)

    monkeypatch.setattr(asyncio.Handle, "_run", _time_callback)
    gc.disable()
    try:
        asyncio.run(run())
        assert resources[0]() is None
    finally:
        gc.enable()


def test_child_shows_why_a_test_failed_before_a_later_test_kills_it(tmp_path: Path) -> None:
    test_file = tmp_path / "test_dies.py"
    test_file.write_text(
        "import os\n"
        "def test_first():\n"
        "    assert False, 'the first reason'\n"
        "def test_second():\n"
        "    os._exit(7)\n",
        encoding="utf-8",
    )

    child = subprocess.run(
        _pytest_command(test_file),
        cwd=BACKEND_ROOT,
        env=_child_environment(tmp_path / "receipt.json"),
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )

    assert child.returncode == 7
    failed = [line for line in child.stdout.splitlines() if line.startswith("FAILED ")]
    assert len(failed) == 1
    assert failed[0].endswith("::test_first - AssertionError: the first reason")


def test_terminated_child_retains_atomic_call_progress_without_values(tmp_path: Path) -> None:
    test_file = tmp_path / "test_progress_blocked.py"
    receipt = tmp_path / "blocked-receipt.json"
    test_file.write_text(
        "import os\n"
        "import socket\n"
        "def test_blocked():\n"
        "    print(os.environ['DUMMY_PROGRESS_SECRET'])\n"
        "    print(\"SELECT * FROM credentials WHERE value='progress-secret'\")\n"
        "    with socket.socket(fileno=int(os.environ['READY_FD'])) as channel:\n"
        "        channel.sendall(b'R')\n"
        "        channel.recv(1)\n",
        encoding="utf-8",
    )
    parent_end, child_end = socket.socketpair()
    with parent_end, child_end:
        child = subprocess.Popen(
            _pytest_command(test_file),
            cwd=BACKEND_ROOT,
            env={**_child_environment(receipt), "READY_FD": str(child_end.fileno())},
            pass_fds=(child_end.fileno(),),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        child_end.close()
        try:
            parent_end.settimeout(60)
            assert parent_end.recv(1) == b"R", "pytest child exited before the call phase"
            child.terminate()
            child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)

    payload = load_progress_receipt(receipt, require_finished=False)
    progress = payload["progress"]
    assert child.returncode != 0
    assert progress["state"] == "running"
    assert progress["active_node_id"] is not None
    assert progress["active_phase"] == "call"
    assert progress["active_node_id"] not in progress["completed_node_ids"]
    serialized = json.dumps(payload, sort_keys=True)
    assert "progress-secret" not in serialized
    assert "SELECT" not in serialized
    assert "credentials" not in serialized


def test_progress_loader_rejects_symlink_receipt(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
    receipt = tmp_path / "receipt.json"
    receipt.symlink_to(target)

    with pytest.raises(ProgressReceiptError, match="unsafe_progress_receipt"):
        load_progress_receipt(receipt, require_finished=False)
