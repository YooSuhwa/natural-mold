from __future__ import annotations

import gc
import os
import subprocess
import sys
from pathlib import Path


def test_a_full_collection_waits_until_the_test_is_over(tmp_path: Path) -> None:
    test_file = tmp_path / "test_trial.py"
    test_file.write_text(
        "import gc\n"
        "import weakref\n"
        "generations = []\n"
        "leftovers = []\n"
        "class Cycle:\n"
        "    def __init__(self):\n"
        "        self.cycle = self\n"
        "def test_with_many_objects():\n"
        "    gc.callbacks.append(lambda _, info: generations.append(info['generation']))\n"
        "    cycle = Cycle()\n"
        "    leftovers.append(weakref.ref(cycle))\n"
        "    objects = [[] for _ in range(200_000)]\n"
        "    assert set(generations) == {0, 1}\n"
        "def test_after_it():\n"
        "    assert 2 in generations\n"
        "    assert leftovers[0]() is None\n"
    )

    child = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.garbage_collection"]
        + ["--rootdir", str(tmp_path), "-c", os.devnull, str(test_file)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert child.returncode == 0, child.stdout


def test_this_suite_runs_with_the_plug_in() -> None:
    assert gc.get_threshold()[2] == 1_000_000
    assert gc.get_freeze_count() > 100_000
