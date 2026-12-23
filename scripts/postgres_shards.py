"""Name the shards of the PostgreSQL integration tests and give each of them its test files.

CI runs every shard in a job of its own. SERIAL runs one test after another: it gets the files
of ``time_sensitive.txt``, which can fail while the computer is busy. The others run several
tests at once. Every job computes the same division, from nothing but the names of the files.

``durations.json`` only keeps the division even. To record the times of a CI run in it:

    gh run download RUN --pattern 'timings-pg-*' --dir FOLDER
    python scripts/postgres_shards.py FOLDER/*/*.json
"""

from __future__ import annotations

import json
import os
import statistics
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Final, Literal, get_args

from ci_timings import digest

Shard = Literal["shard-1", "shard-2", "shard-3", "shard-4"]
SHARDS: Final[tuple[Shard, ...]] = get_args(Shard)
SERIAL: Final[Shard] = "shard-4"
WORKERS: Final = "4"

BACKEND: Final = Path(__file__).resolve().parents[1] / "backend"
TIME_SENSITIVE: Final = BACKEND / "tests/integration/time_sensitive.txt"
DURATIONS: Final = BACKEND / "tests/integration/durations.json"


def worker_count(kind: str) -> int:
    """Return how many tests a run executes at once; MOLDY_PG_WORKERS=1 goes back to one."""
    if kind not in SHARDS or kind == SERIAL:
        return 1
    return int(os.environ.get("MOLDY_PG_WORKERS", WORKERS))


def time_sensitive_files() -> set[str]:
    lines = TIME_SENSITIVE.read_text(encoding="utf-8").splitlines()
    return {file for line in lines if (file := line.partition("#")[0].strip())}


def divide(files: Iterable[str]) -> dict[str, Shard]:
    """Give out the longest files first, each to the shard with the least to do so far."""
    recorded: dict[str, float] = json.loads(DURATIONS.read_text(encoding="utf-8"))
    usual = statistics.median(recorded.values())
    seconds = {file: recorded.get(file, usual) for file in files}
    division: dict[str, Shard] = dict.fromkeys(time_sensitive_files() & seconds.keys(), SERIAL)
    load: dict[Shard, float] = {shard: 0.0 for shard in SHARDS if shard != SERIAL}
    for file in sorted(seconds.keys() - division.keys(), key=lambda file: (-seconds[file], file)):
        shard = min(load, key=load.__getitem__)
        division[file] = shard
        load[shard] += seconds[file]
    return division


def record(timings: list[Path]) -> None:
    """Take over the times of a run, and forget the files that no longer exist."""
    measured: Counter[str] = Counter()
    for path in timings:
        measured.update(json.loads(path.read_text(encoding="utf-8"))["files_ns"])
    recorded: dict[str, float] = json.loads(DURATIONS.read_text(encoding="utf-8"))
    for path in (BACKEND / "tests").rglob("test_*.py"):
        file = path.relative_to(BACKEND).as_posix()
        if elapsed := measured[digest(file)]:
            recorded[file] = round(elapsed / 1e9, 1)
    kept = {file: recorded[file] for file in sorted(recorded) if (BACKEND / file).is_file()}
    DURATIONS.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    record([Path(name) for name in sys.argv[1:]])
